// Copyright 2026 Codemowers OÜ
// SPDX-License-Identifier: Apache-2.0

package tests

import (
	"bytes"
	"io"
	"os/exec"
	"testing"

	"go.yaml.in/yaml/v3"
)

func TestKubeflowCOSIStorage(t *testing.T) {
	for _, fixture := range []string{"external", "in-cluster"} {
		t.Run(fixture, func(t *testing.T) { testKubeflowCOSIStorage(t, fixture) })
	}
}

func testKubeflowCOSIStorage(t *testing.T, fixture string) {
	data := render(t, fixture)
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
		if obj["kind"] == nil {
			continue
		}
		kind := obj["kind"].(string)
		if obj["apiVersion"] == "s3.onyxia.sh/v1alpha1" {
			t.Fatal("COSI must not create MinIO requests")
		}
		if kind == "Namespace" {
			t.Fatal("Kubeflow must not own its Namespace")
		}
		objects[kind+"/"+metadata(obj)["name"].(string)] = obj
	}
	claim := objects["BucketClaim/artifacts"]
	access := objects["BucketAccess/artifacts"]
	if get(claim, "spec.bucketClassName") != "standard" || get(access, "spec.bucketAccessClassName") != "standard" {
		t.Fatal("Kubeflow must use the standard COSI classes")
	}
	for _, obj := range []map[string]any{claim, access} {
		if obj["apiVersion"] != "objectstorage.k8s.io/v1alpha2" {
			t.Fatal("Kubeflow COSI resources must use v1alpha2")
		}
		annotations := metadata(obj)["annotations"].(map[string]any)
		if annotations["helm.sh/resource-policy"] != "keep" {
			t.Fatal("artifact requests must be retained")
		}
	}

	spec := access["spec"].(map[string]any)
	if spec["bucketClaimName"] != nil || spec["credentialsSecretName"] != nil {
		t.Fatal("legacy v1alpha1 access fields remain")
	}
	claims := spec["bucketClaims"].([]any)
	if len(claims) != 1 {
		t.Fatal("expected one artifact claim")
	}
	grant := claims[0].(map[string]any)
	if grant["bucketClaimName"] != "artifacts" || grant["accessSecretName"] != "kubeflow-artifacts-cosi" || get(grant, "accessModes.objectData") != "ReadWrite" {
		t.Fatal("artifact access must request read/write access and the adapter Secret")
	}

	if _, ok := objects["ConfigMap/kfp-launcher"]["data"]; ok {
		t.Fatal("Helm must not overwrite dynamically generated launcher data")
	}
	install := objects["ConfigMap/pipeline-install-config"]["data"].(map[string]any)
	if install["bucketName"] != nil || install["defaultPipelineRoot"] != nil || install["ALLOWED_ARTIFACT_ENDPOINTS"] != nil {
		t.Fatal("bucket metadata must come from COSI")
	}
	if objects["Secret/mlpipeline-minio-artifact"]["data"] != nil {
		t.Fatal("credentials must not be stored in chart values")
	}
	for _, name := range []string{"ml-pipeline", "ml-pipeline-ui"} {
		pod := get(objects["Deployment/"+name], "spec.template.spec").(map[string]any)
		for _, c := range pod["containers"].([]any) {
			for _, e := range c.(map[string]any)["env"].([]any) {
				env := e.(map[string]any)
				if env["name"] == "OBJECTSTORECONFIG_HOST" || env["name"] == "MINIO_HOST" || env["name"] == "AWS_REGION" {
					if get(env, "valueFrom.secretKeyRef.name") != "mlpipeline-minio-artifact" || env["value"] != nil {
						t.Fatalf("%s must resolve storage endpoint metadata from the COSI adapter", name)
					}
				}
			}
		}
	}
	role := objects["Role/cosi-credentials"]
	for _, item := range role["rules"].([]any) {
		rule := item.(map[string]any)
		if len(rule["resourceNames"].([]any)) == 0 {
			t.Fatal("COSI adapter permissions must name individual resources")
		}
		for _, verb := range rule["verbs"].([]any) {
			if verb != "get" && verb != "patch" {
				t.Fatal("COSI adapter must not create or delete resources")
			}
		}
	}
}

func TestKubeflowCOSIConversion(t *testing.T) {
	output, err := exec.Command("python3", "test_cosi_credentials.py").CombinedOutput()
	if err != nil {
		t.Fatalf("COSI adapter conversion: %v\n%s", err, output)
	}
}
