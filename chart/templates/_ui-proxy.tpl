{{/*
Copyright 2026 Codemowers OÜ
SPDX-License-Identifier: Apache-2.0
*/}}
{{- /* oauth2-proxy sidecar for ml-pipeline-ui; the redirect URL follows the
request host, so short hostnames expanded by the platform keep working. */}}
{{- define "kubeflow.uiProxy" -}}
name: oauth2-proxy
image: {{ .Values.oidc.proxyImage }}
args:
  - --provider=oidc
  - --http-address=0.0.0.0:4180
  - --upstream=http://127.0.0.1:3000/
  - --scope=openid profile email
  - --code-challenge-method=S256
  - --reverse-proxy=true
  - --skip-provider-button=true
  - --email-domain=*
  - --cookie-name=__Host-kubeflow
  - --cookie-secure=true
  - --cookie-samesite=lax
  - --pass-access-token=false
  - --pass-authorization-header=false
  - --pass-basic-auth=false
  - --pass-user-headers=false
env:
  - name: OAUTH2_PROXY_CLIENT_ID
    valueFrom:
      secretKeyRef:
        name: oidc-client-kubeflow-owner-secrets
        key: OIDC_CLIENT_ID
  - name: OAUTH2_PROXY_CLIENT_SECRET
    valueFrom:
      secretKeyRef:
        name: oidc-client-kubeflow-owner-secrets
        key: OIDC_CLIENT_SECRET
  - name: OAUTH2_PROXY_OIDC_ISSUER_URL
    valueFrom:
      secretKeyRef:
        name: oidc-client-kubeflow-owner-secrets
        key: OIDC_IDP_URI
  - name: OAUTH2_PROXY_COOKIE_SECRET
    valueFrom:
      secretKeyRef:
        name: kubeflow-oauth2-proxy
        key: cookie-secret
ports:
  - name: oauth2-proxy
    containerPort: 4180
readinessProbe:
  httpGet:
    path: /ready
    port: oauth2-proxy
livenessProbe:
  httpGet:
    path: /ping
    port: oauth2-proxy
resources:
  requests:
    cpu: 10m
    memory: 32Mi
  limits:
    memory: 128Mi
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  runAsNonRoot: true
  runAsUser: 65532
  runAsGroup: 65532
  capabilities:
    drop: [ALL]
{{- end }}
