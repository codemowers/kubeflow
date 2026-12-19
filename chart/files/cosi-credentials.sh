#!/bin/sh
# Copyright 2026 Codemowers OÜ
# SPDX-License-Identifier: Apache-2.0
set -eu
credentials=${COSI_CREDENTIALS_DIR:-/cosi}

k() {
  kubectl --cache-dir=/tmp/kubectl-cache --namespace="$POD_NAMESPACE" "$@"
}

sync_config() {
  # Kubernetes projects the COSI credential Secret; no API permission to read
  # arbitrary Secrets, or the provisioner's root credential, is required.
  # Resolve one projected Secret revision so a rotation cannot mix old/new keys.
  snapshot="$credentials"
  if [ -L "$credentials/..data" ]; then
    snapshot=$(readlink -f "$credentials/..data") || return 1
  fi
  configuration=$(jq -nce \
    --rawfile protocol "$snapshot/COSI_PROTOCOL" \
    --rawfile bucket "$snapshot/BUCKET_NAME" \
    --rawfile endpoint "$snapshot/AWS_ENDPOINT_URL" \
    --rawfile region "$snapshot/AWS_DEFAULT_REGION" \
    --rawfile addressing "$snapshot/AWS_S3_ADDRESSING_STYLE" \
    --rawfile access "$snapshot/AWS_ACCESS_KEY_ID" \
    --rawfile secret "$snapshot/AWS_SECRET_ACCESS_KEY" '
    select($protocol == "S3" and $addressing == "path") |
    select([$bucket, $endpoint, $region, $access, $secret] | all(.[]; length > 0)) |
    ($endpoint | capture("^(?<scheme>https?)://(?<host>[^/:]+)(:(?<port>[0-9]+))?/?$")) as $url |
    {bucket: $bucket, accesskey: $access, secretkey: $secret,
     host: $url.host, port: ($url.port // (if $url.scheme == "https" then "443" else "80" end)),
     secure: ($url.scheme == "https"), region: $region,
     endpoint: ($endpoint | sub("/$"; "")), authority: ($endpoint | sub("^https?://"; "") | sub("/$"; ""))}
  ') || return 1
  checksum=$(printf '%s' "$configuration" | sha256sum | cut -d ' ' -f 1)

  printf '%s' "$configuration" | jq -c '{data: {
    bucketName: .bucket, defaultPipelineRoot: ("s3://" + .bucket + "/runs"),
    ALLOWED_ARTIFACT_ENDPOINTS: .endpoint}}
  ' | k patch configmap pipeline-install-config --type=merge --patch-file=/dev/stdin >/dev/null || return 1

  printf '%s' "$configuration" | jq -c '{data: {
    defaultPipelineRoot: ("s3://" + .bucket + "/runs"),
    providers: ({s3: {default: {endpoint: .authority, disableSSL: (.secure | not),
      forcePathStyle: true, region: .region, credentials: {fromEnv: false,
      secretRef: {secretName: "mlpipeline-minio-artifact", accessKeyKey: "accesskey", secretKeyKey: "secretkey"}}}}} | tojson)}}
  ' | k patch configmap kfp-launcher --type=merge --patch-file=/dev/stdin >/dev/null || return 1

  printf '%s' "$configuration" | jq -c '{data: {"default-v1": ({archiveLogs: true, s3: {
    endpoint: .authority, bucket: .bucket, region: .region, insecure: (.secure | not),
    keyFormat: "private-artifacts/{{workflow.namespace}}/{{workflow.name}}/{{pod.name}}",
    accessKeySecret: {name: "mlpipeline-minio-artifact", key: "accesskey"},
    secretKeySecret: {name: "mlpipeline-minio-artifact", key: "secretkey"}}} | tojson)}}
  ' | k patch configmap artifact-repositories --type=merge --patch-file=/dev/stdin >/dev/null || return 1

  # Publish credentials last: API/UI Pods cannot start with a missing key.
  printf '%s' "$configuration" | jq -c --arg checksum "$checksum" '{
    metadata: {annotations: {"codemowers.io/cosi-source-hash": $checksum}},
    data: {accesskey: (.accesskey | @base64), secretkey: (.secretkey | @base64),
           host: (.host | @base64), port: (.port | @base64),
           secure: (.secure | tostring | @base64), region: (.region | @base64)}}
  ' | k patch secret mlpipeline-minio-artifact --type=merge --patch-file=/dev/stdin >/dev/null || return 1

  # Credential rotation changes the Pod template once; unchanged hashes do not
  # cause a rollout. Reconcile this even after a transient API failure.
  for deployment in ml-pipeline ml-pipeline-ui; do
    k patch deployment "$deployment" --type=merge -p \
      "{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"codemowers.io/cosi-source-hash\":\"$checksum\"}}}}}" >/dev/null || return 1
  done
}

if [ "${1:-watch}" = once ]; then
  sync_config
  exit
fi
while true; do
  if sync_config; then
    touch /tmp/cosi-synced
    sleep 30
  else
    rm -f /tmp/cosi-synced
    echo 'Waiting for COSI credentials and Kubeflow configuration' >&2
    sleep 5
  fi
done
