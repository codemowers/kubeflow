// Copyright 2026 Codemowers OÜ
// SPDX-License-Identifier: Apache-2.0

package tests

import (
	"bytes"
	"encoding/json"
	"io"
	"strings"
	"testing"

	"go.yaml.in/yaml/v3"
)

func TestKubeflowCNPGDeployment(t *testing.T) {
	data := render(t, "in-cluster", "--include-crds")
	objects := map[string]map[string]any{}
	decoder := yaml.NewDecoder(bytes.NewReader(data))
	for {
		var obj map[string]any
		if err := decoder.Decode(&obj); err != nil {
			if err == io.EOF {
				break
			}
			t.Fatal(err)
		}
		if len(obj) == 0 {
			continue
		}
		kind := obj["kind"].(string)
		name := obj["metadata"].(map[string]any)["name"].(string)
		if kind == "CustomResourceDefinition" && get(obj, "spec.group") == "argoproj.io" {
			t.Fatal("Argo CRDs must be owned by the independent official chart")
		}
		if (kind == "Deployment" && name == "workflow-controller") ||
			(kind == "ServiceAccount" && name == "argo") ||
			(kind == "ConfigMap" && name == "workflow-controller-configmap") {
			t.Fatalf("bundled Argo resource must be removed: %s/%s", kind, name)
		}
		if kind == "Namespace" || name == "mysql" || name == "mysql-secret" || name == "seaweedfs" {
			t.Fatalf("unexpected bundled dependency: %s/%s", kind, name)
		}
		objects[kind+"/"+name] = obj
	}
	for _, key := range []string{"Cluster/database", "Database/cachedb", "Database/mlmdpostgres",
		"Certificate/database", "BucketClaim/artifacts", "BucketAccess/artifacts", "Deployment/ml-pipeline"} {
		if objects[key] == nil {
			t.Fatalf("missing dependency %s", key)
		}
	}
	config := objects["ConfigMap/pipeline-install-config"]["data"].(map[string]any)
	if config["DBDriverName"] != "pgx" || config["postgresHost"] != "database-rw.kubeflow.svc" {
		t.Fatalf("unexpected database configuration: %v", config)
	}
	var params map[string]string
	if err := json.Unmarshal([]byte(config["postgresExtraParams"].(string)), &params); err != nil || params["sslmode"] != "verify-full" {
		t.Fatalf("PostgreSQL clients must verify TLS: %v, %v", params, err)
	}
	api := objects["Deployment/ml-pipeline"]
	containers := get(api, "spec.template.spec.containers").([]any)
	args := containers[0].(map[string]any)["args"].([]any)
	if args[0] != "--pipelinesStoreKubernetes=true" {
		t.Fatal("pipeline definitions must use Kubernetes storage")
	}
	// Service-link injection may be disabled cluster-wide. Without these
	// explicit endpoints the API exits before it starts serving requests.
	env := map[string]any{}
	for _, item := range containers[0].(map[string]any)["env"].([]any) {
		e := item.(map[string]any)
		env[e["name"].(string)] = e["value"]
	}
	if env["ML_PIPELINE_VISUALIZATIONSERVER_SERVICE_HOST"] != "ml-pipeline-visualizationserver.kubeflow.svc" ||
		env["ML_PIPELINE_VISUALIZATIONSERVER_SERVICE_PORT"] != "8888" {
		t.Fatal("API must explicitly configure the visualization service endpoint")
	}
	metadata := objects["Deployment/metadata-grpc-deployment"]
	uiContainers := get(objects["Deployment/ml-pipeline-ui"], "spec.template.spec.containers").([]any)
	uiEnv := map[string]any{}
	for _, item := range uiContainers[0].(map[string]any)["env"].([]any) {
		e := item.(map[string]any)
		uiEnv[e["name"].(string)] = e["value"]
	}
	if uiEnv["ML_PIPELINE_SERVICE_HOST"] != "ml-pipeline.kubeflow.svc" || uiEnv["ML_PIPELINE_SERVICE_PORT"] != "8888" {
		t.Fatal("UI must explicitly configure its backend API endpoint")
	}
	if uiEnv["METADATA_ENVOY_SERVICE_SERVICE_HOST"] != "metadata-envoy-service.kubeflow.svc" || uiEnv["METADATA_ENVOY_SERVICE_SERVICE_PORT"] != "9090" {
		t.Fatal("UI must explicitly configure its ML Metadata endpoint")
	}
	containers = get(metadata, "spec.template.spec.containers").([]any)
	if len(containers) != 2 || containers[1].(map[string]any)["image"] != "ghcr.io/cloudnative-pg/pgbouncer:1.25.1" {
		t.Fatal("legacy MLMD requires the PostgreSQL authentication/TLS adapter")
	}
	proxy := objects["ConfigMap/metadata-postgresql-tls"]["data"].(map[string]any)["pgbouncer.ini"].(string)
	for _, requirement := range []string{"listen_addr = 127.0.0.1", "server_tls_sslmode = verify-full", "server_tls_protocols = tlsv1.3"} {
		if !strings.Contains(proxy, requirement) {
			t.Errorf("metadata adapter missing %q", requirement)
		}
	}
}

func TestUIOAuth2ProxySidecar(t *testing.T) {
	rendered := objects(t, render(t, "in-cluster"))
	containers := get(rendered["Deployment/ml-pipeline-ui"], "spec.template.spec.containers").([]any)
	proxy := containers[len(containers)-1].(map[string]any)
	if proxy["name"] != "oauth2-proxy" {
		t.Fatal("ml-pipeline-ui needs the oauth2-proxy sidecar")
	}
	rule := get(rendered["Ingress/kubeflow"], "spec.rules").([]any)[0].(map[string]any)
	path := get(rule, "http.paths").([]any)[0].(map[string]any)
	if get(path, "backend.service.name") != "ml-pipeline-ui-oauth2-proxy" {
		t.Fatal("the Ingress must reach the UI only through oauth2-proxy")
	}
	port := get(rendered["Service/ml-pipeline-ui-oauth2-proxy"], "spec.ports").([]any)[0].(map[string]any)
	if port["targetPort"] != "oauth2-proxy" {
		t.Fatal("the proxy Service must target the sidecar port")
	}
	if rendered["OIDCClient/kubeflow"] == nil || rendered["StringSecret/kubeflow-oauth2-proxy"] == nil {
		t.Fatal("the sidecar needs its OIDCClient and cookie secret")
	}

	// Without groups Passmower would admit everyone: publish nothing.
	open := objects(t, render(t, "in-cluster", "--set", "oidc.allowedGroups=null"))
	for _, key := range []string{"Ingress/kubeflow", "OIDCClient/kubeflow"} {
		if open[key] != nil {
			t.Fatalf("%s rendered without oidc.allowedGroups", key)
		}
	}
	if n := len(get(open["Deployment/ml-pipeline-ui"], "spec.template.spec.containers").([]any)); n != len(containers)-1 {
		t.Fatal("the sidecar must not render without oidc.allowedGroups")
	}
}
