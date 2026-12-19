// Copyright 2026 Codemowers OÜ
// SPDX-License-Identifier: Apache-2.0

package tests

import (
	"os"
	"reflect"
	"strings"
	"testing"

	"go.yaml.in/yaml/v3"
)

var monitoringAPIs = []string{
	"--api-versions", "monitoring.coreos.com/v1/PodMonitor",
	"--api-versions", "monitoring.coreos.com/v1/PrometheusRule",
}

func TestMonitoringNeedsPrometheusOperator(t *testing.T) {
	for key := range objects(t, render(t, "in-cluster")) {
		if strings.HasPrefix(key, "PodMonitor/") || strings.HasPrefix(key, "PrometheusRule/") {
			t.Fatalf("%s rendered without the monitoring.coreos.com API", key)
		}
	}
}

func TestMonitoring(t *testing.T) {
	rendered := objects(t, render(t, "in-cluster", monitoringAPIs...))
	for name, app := range map[string]string{
		"ml-pipeline":                   "ml-pipeline",
		"ml-pipeline-scheduledworkflow": "ml-pipeline-scheduledworkflow",
	} {
		monitor := rendered["PodMonitor/"+name]
		if monitor == nil || get(monitor, "spec.selector.matchLabels.app") != app {
			t.Fatalf("PodMonitor %s must select app=%s", name, app)
		}
	}

	// The rule is static YAML imported verbatim, so Helm cannot rewrite it.
	data, err := os.ReadFile("../chart/files/kubeflow-prometheusrules.yaml")
	if err != nil {
		t.Fatal(err)
	}
	var static map[string]any
	if err := yaml.Unmarshal(data, &static); err != nil {
		t.Fatal(err)
	}
	rule := rendered["PrometheusRule/kubeflow"]
	if !reflect.DeepEqual(rule, static) {
		t.Fatal("rendered PrometheusRule differs from files/kubeflow-prometheusrules.yaml")
	}
	for _, group := range get(rule, "spec.groups").([]any) {
		for _, item := range group.(map[string]any)["rules"].([]any) {
			r := item.(map[string]any)
			// Generic workload health belongs to cluster-wide rules.
			if strings.Contains(r["expr"].(string), "kube_") || strings.Contains(r["expr"].(string), "up{") {
				t.Errorf("%s uses generic kube-state-metrics series", r["alert"])
			}
			for _, key := range []string{"summary", "description"} {
				if strings.TrimSpace(get(r, "annotations."+key).(string)) == "" {
					t.Errorf("%s lacks %s", r["alert"], key)
				}
			}
		}
	}
}

func TestCredentialAdapterCannotPatchWorkloads(t *testing.T) {
	role := objects(t, render(t, "in-cluster"))["Role/cosi-credentials"]
	for _, item := range role["rules"].([]any) {
		for _, group := range item.(map[string]any)["apiGroups"].([]any) {
			if group != "" {
				t.Fatalf("adapter may only patch core Secrets and ConfigMaps, got group %q", group)
			}
		}
	}
}
