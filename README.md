<!--
Copyright 2026 Codemowers OÜ
SPDX-License-Identifier: Apache-2.0
-->

# Kubeflow Pipelines

Opinionated Helm chart for Kubeflow Pipelines 2.18.0 in Kubernetes-native
mode. The database is always a CloudNativePG Cluster and artifact storage is
always a COSI bucket; there is no MySQL, MinIO or static S3 credential option.

```sh
kubectl create namespace kubeflow
helm install kubeflow oci://ghcr.io/codemowers/charts/kubeflow \
  --namespace kubeflow --version 0.4.0 -f values.yaml
```

Upstream manifests pin namespace `kubeflow`. Install separately:

- CloudNativePG and cert-manager
- a COSI v1alpha2 controller and driver
- Argo Workflows, watching all namespaces
- Passmower and secret-generator, for the UI login

| Value | Meaning |
|---|---|
| `ingress.host` | UI hostname, default `kubeflow`. |
| `oidc.allowedGroups` | Passmower groups admitted to the UI; empty admits every Passmower user. |
| `oidc.proxyImage` | oauth2-proxy image of the UI sidecar. |
| `objectStorage.bucketClassName`, `objectStorage.bucketAccessClassName` | COSI classes, default `standard`. |
| `objectStorage.egressPeers`, `objectStorage.port` | NetworkPolicy peers and port of an in-cluster object store. |
| `objectStorage.adapterImage` | Image of the COSI credential adapter. |
| `database.storage`, `database.image` | CloudNativePG volume size and PostgreSQL image. |

## UI

`chart/templates/ml-pipeline-ui-deployment.yaml` runs the UI with an
oauth2-proxy sidecar that logs users in through Passmower OIDCClient `kubeflow`.
The Ingress reaches only the proxy.

## Storage

`BucketClaim/artifacts` and `BucketAccess/artifacts` request the bucket; with
the CNPG Cluster they survive Helm uninstall. The `cosi-credentials` Deployment
converts the COSI Secret into Kubeflow's credential Secret, pipeline and
launcher configuration, and the namespace's Argo artifact repository. Restart
`ml-pipeline` and `ml-pipeline-ui` after a credential rotation.

The CNPG Cluster sets only image and storage size; instances, placement and
StorageClass are CNPG defaults unless an admission policy sets them.

## Network

NetworkPolicies isolate the namespace. Ingress from Traefik and Prometheus and
DNS egress come from cluster-wide policy.

## Monitoring

With `monitoring.coreos.com/v1` present, PodMonitors scrape `ml-pipeline` and
`ml-pipeline-scheduledworkflow`, and PrometheusRule `kubeflow` alerts when the
recurring-run queue stays non-empty.

## MNIST example

```sh
python3 -m pip install kfp==2.18.0
python3 examples/mnist.py
kubectl apply -f examples/mnist.yaml
```

This registers the pipeline; start a run from the UI.

## Development

```sh
python3 scripts/import-upstream.py /path/to/pipelines-2.18.0   # regenerate chart/templates/upstream
make check
make render   # .build/rendered.yaml
```

Do not hand-edit `chart/templates/upstream`; change the importer. The UI
Deployment is the exception: it is a chart template, updated by hand. Tags
`vMAJOR.MINOR.PATCH` publish the chart.
