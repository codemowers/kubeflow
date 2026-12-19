// Copyright 2026 Codemowers OÜ
// SPDX-License-Identifier: Apache-2.0

package tests

import (
	"bytes"
	"io"
	"reflect"
	"strings"
	"testing"

	"go.yaml.in/yaml/v3"
)

func kubeflowPolicies(t *testing.T) map[string]policy {
	t.Helper()
	// Synthetic identities exercise the configurable allowlists; they are not
	// assumed to be the destination cluster's actual GitOps credentials.
	data := render(t, "in-cluster",
		"--set-json", `admission.definitionWriterUsernames=["system:serviceaccount:gitops:writer"]`,
		"--set-json", `admission.definitionWriterGroups=["github.com:codemowers:admins","ml-maintainers"]`)
	decoder := yaml.NewDecoder(bytes.NewReader(data))
	result := map[string]policy{}
	for {
		var p policy
		if err := decoder.Decode(&p); err != nil {
			if err == io.EOF {
				break
			}
			t.Fatal(err)
		}
		if p.Kind == "ValidatingAdmissionPolicy" {
			result[p.Metadata.Name] = p
		}
	}
	if len(result) != 2 {
		t.Fatalf("expected two policies, got %d", len(result))
	}
	return result
}

func TestKubeflowAuditBindings(t *testing.T) {
	data := render(t, "in-cluster", "--show-only", "templates/admission-policies/definition-writers-validation.yaml", "--show-only", "templates/admission-policies/native-api-validation.yaml")
	decoder := yaml.NewDecoder(bytes.NewReader(data))
	bindings := map[string]bool{}
	for {
		var p struct {
			Kind     string
			Metadata struct {
				Name        string
				Annotations map[string]string
			}
			Spec struct {
				PolicyName        string   `yaml:"policyName"`
				ValidationActions []string `yaml:"validationActions"`
				MatchConstraints  struct {
					ResourceRules []struct {
						Resources []string
					} `yaml:"resourceRules"`
				} `yaml:"matchConstraints"`
			}
		}
		if err := decoder.Decode(&p); err != nil {
			if err == io.EOF {
				break
			}
			t.Fatal(err)
		}
		switch p.Kind {
		case "ValidatingAdmissionPolicyBinding":
			if !reflect.DeepEqual(p.Spec.ValidationActions, []string{"Audit"}) {
				t.Fatalf("%s must remain audit-only: %v", p.Metadata.Name, p.Spec.ValidationActions)
			}
			bindings[p.Spec.PolicyName] = true
		case "ValidatingAdmissionPolicy":
			if strings.TrimSpace(p.Metadata.Annotations["kubernetes.io/description"]) == "" {
				t.Errorf("%s lacks a description", p.Metadata.Name)
			}
			if p.Metadata.Name == "kubeflow-definition-writers" {
				if len(p.Spec.MatchConstraints.ResourceRules) != 1 ||
					!reflect.DeepEqual(p.Spec.MatchConstraints.ResourceRules[0].Resources, []string{"pipelines", "pipelineversions"}) {
					t.Fatal("definition writer policy must target main resources only, preserving status writes")
				}
			}
		default:
			t.Fatalf("unexpected resource %q in admission-only chart", p.Kind)
		}
	}
	if !reflect.DeepEqual(bindings, map[string]bool{"kubeflow-native-api": true, "kubeflow-definition-writers": true}) {
		t.Fatalf("unexpected policy bindings: %v", bindings)
	}
}

func TestKubeflowNativeAPI(t *testing.T) {
	p := kubeflowPolicies(t)["kubeflow-native-api"]
	e := newEvaluator(t)
	for _, tc := range []struct {
		name    string
		command []any
		args    []any
		allowed bool
	}{
		{"native", []any{"/bin/apiserver"}, []any{"--pipelinesStoreKubernetes=true", "--config=/config"}, true},
		{"disabled", []any{"/bin/apiserver"}, []any{"--pipelinesStoreKubernetes=false"}, false},
		{"missing", []any{"/bin/apiserver"}, []any{"--config=/config"}, false},
		{"no-args", []any{"/bin/apiserver"}, nil, false},
		{"default-entrypoint", nil, []any{"--pipelinesStoreKubernetes=true"}, false},
		{"duplicate", []any{"/bin/apiserver"}, []any{"--pipelinesStoreKubernetes=true", "--pipelinesStoreKubernetes=true"}, false},
		{"override", []any{"/bin/apiserver"}, []any{"--pipelinesStoreKubernetes=true", "--pipelinesStoreKubernetes=false"}, false},
		{"single-dash-override", []any{"/bin/apiserver"}, []any{"--pipelinesStoreKubernetes=true", "-pipelinesStoreKubernetes=false"}, false},
		{"split-override", []any{"/bin/apiserver"}, []any{"--pipelinesStoreKubernetes=true", "--pipelinesStoreKubernetes", "false"}, false},
		{"flag-after-terminator", []any{"/bin/apiserver"}, []any{"--", "--pipelinesStoreKubernetes=true"}, false},
		{"flag-after-positional", []any{"/bin/apiserver"}, []any{"ignored", "--pipelinesStoreKubernetes=true"}, false},
		{"shell", []any{"/bin/sh", "-c"}, []any{"--pipelinesStoreKubernetes=true"}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c := map[string]any{"name": "ml-pipeline-api-server"}
			if tc.command != nil {
				c["command"] = tc.command
			}
			if tc.args != nil {
				c["args"] = tc.args
			}
			obj := map[string]any{"metadata": map[string]any{"name": "ml-pipeline"}}
			set(obj, "spec.template.spec.containers", []any{c})
			a := map[string]any{"object": obj, "request": map[string]any{"namespace": "kubeflow"}}
			if !matches(t, e, p, a) {
				t.Fatal("API Deployment must match")
			}
			if got := e.eval(p.Spec.Validations[0].Expression, a); got != tc.allowed {
				t.Fatalf("validation = %v, want %v", got, tc.allowed)
			}
			obj["metadata"].(map[string]any)["name"] = "other"
			if matches(t, e, p, a) {
				t.Fatal("unrelated Deployment must not match")
			}
		})
	}
}

func TestKubeflowDefinitionWriterIdentities(t *testing.T) {
	p := kubeflowPolicies(t)["kubeflow-definition-writers"]
	e := newEvaluator(t)
	for _, tc := range []struct {
		name, username string
		groups         []any
		allowed        bool
	}{
		{"gitops", "system:serviceaccount:gitops:writer", []any{"system:authenticated"}, true},
		{"admin", "alice", []any{"github.com:codemowers:admins"}, true},
		{"additional-group", "alice", []any{"ml-maintainers"}, true},
		{"api-upload", "system:serviceaccount:kubeflow:ml-pipeline", []any{"system:serviceaccounts", "system:serviceaccounts:kubeflow", "system:authenticated"}, false},
		{"other-controller", "system:serviceaccount:kubeflow:controller", []any{"system:serviceaccounts:kubeflow"}, false},
		{"unlisted-user", "bob", []any{"system:authenticated"}, false},
		{"username-lookalike", "system:serviceaccount:other:writer", []any{}, false},
	} {
		for _, operation := range []string{"CREATE", "UPDATE", "DELETE"} {
			t.Run(tc.name+"/"+operation, func(t *testing.T) {
				// DELETE has a null object; the identity rule must not dereference it.
				a := map[string]any{"object": nil, "oldObject": nil, "variables": map[string]any{}, "request": map[string]any{
					"operation": operation,
					"userInfo":  map[string]any{"username": tc.username, "groups": tc.groups},
				}}
				for _, v := range p.Spec.Variables {
					a["variables"].(map[string]any)[v.Name] = e.eval(v.Expression, a)
				}
				if got := e.eval(p.Spec.Validations[0].Expression, a); got != tc.allowed {
					t.Fatalf("validation = %v, want %v", got, tc.allowed)
				}
			})
		}
	}
}
