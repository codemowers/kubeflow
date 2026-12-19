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
{{- range $resource := $resources }}
{{- if or (eq $resource.kind $kind) (and (eq $kind "Deployment") (not (has $resource.kind (list "Deployment" "StatefulSet" "DaemonSet" "CronJob" "Job")))) }}
---
{{ toYaml $resource }}
{{- end }}
{{- end }}
{{- end }}
{{- end }}
