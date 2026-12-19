{{/*
Copyright 2026 Codemowers OÜ
SPDX-License-Identifier: Apache-2.0
*/}}
{{- define "kubeflow.renderResources" -}}
{{- $kind := .kind -}}
{{- $root := .root -}}
{{- with $root -}}
{{- /* Upstream manifests pin namespace kubeflow; the release namespace is not used. */}}
{{- $resources := list }}
{{- range $path, $_ := .Files.Glob "files/resources/*.yaml" }}
{{- $resources = append $resources ($root.Files.Get $path | fromYaml) }}
{{- end }}
{{- $configs := dict }}
{{- $_ := set $configs "metadata-postgresql-tls" (include (print $root.Template.BasePath "/metadata-postgresql-tls.yaml") $root) }}
{{- range $resource := $resources }}
{{- if eq $resource.kind "ConfigMap" }}
{{- $_ := set $configs $resource.metadata.name $resource.data }}
{{- end }}
{{- end }}
{{- range $resource := $resources }}
{{- if eq $resource.kind "Deployment" }}
{{- if not (hasKey $resource.spec.template.metadata "annotations") }}
{{- $_ := set $resource.spec.template.metadata "annotations" (dict) }}
{{- end }}
{{- $_ := set $resource.spec.template.metadata.annotations "checksum/config" (toJson $configs | sha256sum) }}
{{- if and (eq $resource.metadata.name "ml-pipeline-ui") $root.Values.ingress.host $root.Values.oidc.allowedGroups }}
{{- $_ := set $resource.spec.template.spec "containers" (append $resource.spec.template.spec.containers (include "kubeflow.uiProxy" $root | fromYaml)) }}
{{- end }}
{{- end }}
{{- if or (eq $resource.kind $kind) (and (eq $kind "Deployment") (not (has $resource.kind (list "Deployment" "StatefulSet" "DaemonSet" "CronJob" "Job")))) }}
---
{{ toYaml $resource }}
{{- end }}
{{- end }}
{{- end }}
{{- end }}
