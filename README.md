<!--
Copyright 2026 Codemowers OÜ
SPDX-License-Identifier: Apache-2.0
-->

# Kubeflow Pipelines

Helm chart for standalone Kubeflow Pipelines 2.18.0 in Kubernetes-native mode:
its CRDs and controllers, a dedicated CloudNativePG Cluster and databases, and
artifact storage through a COSI v1alpha2 bucket. There is no MySQL, Istio,
bundled object store, static S3 credential or Namespace manifest.

The chart is published as `oci://ghcr.io/codemowers/charts/kubeflow`. Install
it as release `kubeflow` into namespace `kubeflow`, which must exist already;
upstream manifests pin that namespace:

```sh
kubectl create namespace kubeflow
helm install kubeflow oci://ghcr.io/codemowers/charts/kubeflow \
  --namespace kubeflow --version 0.3.0 -f values.yaml
```

Prerequisites, installed independently:

- CloudNativePG and cert-manager.
- Argo Workflows (for example the official `argo-workflows` chart) with its CRDs
  and a controller watching all namespaces. Kubeflow keeps its own
  pipeline-runner RBAC and ML-specific CRDs; it does not vendor Argo CRDs.
- A COSI v1alpha2 controller and driver serving the configured BucketClass and
  BucketAccessClass, for example SILO COSI or Ceph COSI.
- Passmower, when `ingress.host` is set, for the UI's OIDC middleware.

| Value | Meaning |
|---|---|
| `ingress.host` | UI hostname. Empty renders no Ingress or OIDC client. |
| `oidc.allowedGroups` | Passmower groups admitted to the UI; required with `ingress.host`. |
| `objectStorage.bucketClassName`, `objectStorage.bucketAccessClassName` | COSI classes for the artifact bucket; default `standard`. |
| `objectStorage.egressPeers`, `objectStorage.port` | NetworkPolicy peers and port for the endpoint COSI publishes. Leave peers empty when cluster-wide policy allows that egress. |
| `objectStorage.adapterImage` | Image running the COSI credential adapter. |
| `database.storage`, `database.image` | CloudNativePG volume size and PostgreSQL image. |
| `admission.definitionWriterUsernames`, `admission.definitionWriterGroups` | Identities allowed to write Pipeline definitions (audit only). |

Both ValidatingAdmissionPolicyBindings use **Audit only**, with no Deny or Warn
action. Even a failed validation with `failurePolicy: Fail` does not reject the
request with these bindings. Audit annotations require Kubernetes audit logging;
the chart does not enable audit logging. There are no mutations.

## Infrastructure and access

- UI: `https://<ingress.host>`, gated by a Passmower middleware admitting
  `oidc.allowedGroups`.
  API, metadata and S3 endpoints are explicit because platform admission disables
  service-link environment injection. The UI's S3 client uses the operator's
  namespace-scoped artifact credentials.
- CNPG Cluster `kubeflow/database`: platform admission selects two replicas,
  placement and the `postgres` StorageClass. `mlpipeline`, `cachedb` and
  `mlmdpostgres` use the operator-generated `database-app` credentials. The
  application role needs CREATEDB because upstream startup code attempts database
  creation even when the operator has already created the database.
- Certificate `kubeflow/database` supplies the platform-required
  `database-internal-tls` Secret. PostgreSQL clients verify the CA and the full
  Service DNS name. The upstream MLMD image has libpq without SSL support;
  its Pod runs CNPG's PgBouncer image on loopback only, authenticating locally
  and opening a verified TLS 1.3 connection to CNPG. Credentials are copied into
  an in-memory volume by an init container and are never stored in chart values.
- Artifacts use a generated COSI bucket through `BucketClaim/artifacts` and
  `BucketAccess/artifacts`. The credential adapter maintains
  `mlpipeline-minio-artifact`, the Secret name upstream Kubeflow expects. The launcher and API use the region
  supplied by COSI. Dataset and run artifacts stay in object storage.
- NetworkPolicies isolate the namespace and allow namespace-local traffic, the
  CNPG operator, configured COSI storage endpoints and public HTTP/HTTPS
  downloads. Ingress from the ingress controller and Prometheus, and DNS
  egress, must be allowed by cluster-wide policy (for example a Cilium
  CiliumClusterwideNetworkPolicy); the chart has no rules for them. Cilium permits Kubernetes API
  access and API-server calls to the native pipeline webhook.

The Cluster, BucketClaim and BucketAccess requests carry `helm.sh/resource-policy: keep` to avoid
deleting their data during uninstall. This is retention, not a backup strategy.
When installed by a Rancher HelmChart, use `failurePolicy: abort` so recovery
does not uninstall backing service requests automatically.

PostgreSQL is the explicit platform choice. Upstream KFP 2.18 describes its
PostgreSQL/MLMD combination as evaluation-only because concurrent first-time
metadata type creation can fail. Keep initial runs sequential; do not interpret
this deployment as qualification for concurrent production training.

## Monitoring

Where the cluster serves `monitoring.coreos.com/v1`, the chart adds PodMonitors
for the API server (`ml-pipeline`, port 8888) and the scheduled-workflow
controller (port 9090) and PrometheusRule `kubeflow` from the static `chart/files/kubeflow-prometheusrules.yaml`.
Kubeflow exports request counts and run, job and queue gauges but no error
counters, so the alerts cover unreachable metrics endpoints, a missing API
server target and a stuck recurring-run queue. Generic workload health such as
unavailable replicas, restarts and failed Jobs is left to cluster-wide rules.

## COSI storage

Kubeflow uses COSI for object storage; there is no other storage backend.
For an in-cluster store such as MinIO behind SILO COSI, set
`objectStorage.egressPeers` to its namespace/pod selectors and `objectStorage.port`
to the port in the published endpoint. For external storage such as Ceph RGW,
leave the peers empty and allow egress with cluster-wide policy.
The chart creates `BucketClaim/artifacts` and `BucketAccess/artifacts` using
COSI v1alpha2 classes `standard`, retaining both requests across Helm uninstall.

COSI generates the bucket name, endpoint, region and scoped credentials in
Secret `kubeflow-artifacts-cosi`. The `cosi-credentials` Deployment reads that
projected Secret (`COSI_PROTOCOL`, `BUCKET_NAME`, `AWS_ENDPOINT_URL`,
`AWS_DEFAULT_REGION`, `AWS_S3_ADDRESSING_STYLE`, `AWS_ACCESS_KEY_ID`,
`AWS_SECRET_ACCESS_KEY`) and maintains Kubeflow's credential format, pipeline/launcher
configuration, and the namespace's default Argo artifact repository. API/UI
storage environment variables use Secret references, read at Pod start; after a
credential rotation, restart `ml-pipeline` and `ml-pipeline-ui`. The adapter can only get/patch specifically named
resources in `kubeflow`; it cannot read the provisioner's root credential.
Credentials are never copied into Helm values or ConfigMaps.

The controller-wide Argo artifact repository is omitted. Workflows
in `kubeflow` resolve the `artifact-repositories` ConfigMap in that namespace,
using its generated bucket and credential Secret. This does not grant workflows
in other namespaces access to the bucket. External Ceph network access comes from
the cluster-wide Cilium policy. The chart allows configured in-cluster storage
peers in addition to its API, DNS and download access.

COSI requires v1alpha2 CRDs and a matching controller/driver (including
SILO COSI or Ceph COSI built against the pinned v1alpha2 API). It requests `objectData: ReadWrite` through
`BucketAccess.spec.bucketClaims`. The adapter accepts S3 path-style credentials;
it rejects incomplete or incompatible Secrets before changing configuration.
It reads a single projected Secret revision during rotation. Stored COSI
v1alpha1 artifacts are not migrated.

COSI-generated bucket names pass KFP's resource-name validation.

## Intended behavior

- `kubeflow-native-api` checks Deployment `kubeflow/ml-pipeline` for the explicit
  native-storage argument first, with a single canonical flag and direct executable.
  Requiring it first prevents a positional argument or `--` from ending flag
  parsing before native mode is selected; both single- and double-dash overrides
  are considered duplicates.
  This targets the expected upstream Deployment; it is not a cluster-wide ban
  on arbitrary API server workloads. Kubernetes-native mode still uses API
  services and may use databases for run history and metadata.
- `kubeflow-definition-writers` checks CREATE, UPDATE and DELETE of Pipeline and
  PipelineVersion main resources in every namespace. Writers are
  `admission.definitionWriterUsernames` and `admission.definitionWriterGroups`,
  both empty by default. No Kubernetes permissions are granted.
  Status subresources are deliberately excluded, preserving controller status
  reporting. Main-resource metadata changes are included, because they can
  change ownership, finalizers and pipeline tags.

Use the exact authenticated GitOps username on the **destination** cluster;
Argo CD may use remote-cluster credentials rather than its local ServiceAccount.
Discover that identity before populating the list. Do not allow the Kubeflow API
ServiceAccount, directly or through an allowed group: in native mode, upload
handlers create the same CRs under that identity. Audit violations should expose
any additional controller writes that need a narrowly scoped exception. Do not
add broad controller or service-account groups.

## Limits and rollout

Audit mode intentionally leaves traditional upload behavior unrestricted. These
drafts cannot disable HTTP/gRPC endpoints or prevent run submissions with inline
pipeline specifications. Before enforcing, verify the controller identities,
status writes, garbage collection, GitOps deletion and a real training run, and
separately configure the API surface to prevent unsupported submission paths.
RBAC controls permissions and NetworkPolicies control connectivity; admission
complements both. Existing Pod security and storage policies cover generated
training workloads; this chart does not duplicate them.

The credential adapter owns the bucket name, pipeline root and allowed artifact
endpoint; the importer omits those dynamic ConfigMap entries and the
`kfp-launcher` data, and points the API and UI storage endpoint variables at the
adapter's Secret.

## MNIST workflow

`examples/mnist.py` is the maintained source. Running it generates the ignored
`examples/mnist.yaml` containing Pipeline and PipelineVersion resources. Do not
commit that generated YAML. The example is excluded from Helm chart rendering and
is compiled and applied separately. The workflow downloads and verifies the 70,000-image MNIST
dataset, trains a CPU PyTorch CNN with a separate validation split, and evaluates
the held-out test set. Model weights, validation/test accuracy, a confusion matrix
and sample predictions are run artifacts. Epochs, learning rate, batch size,
seed and the minimum test accuracy are configurable. Defaults are three epochs
and a 98% test-accuracy gate. It is not an inference service.

```sh
python3 -m pip install kfp==2.18.0
python3 examples/mnist.py
kubectl apply -f examples/mnist.yaml
```

Applying definitions does not start training. Start a run of the registered
version when ready. Python and CPU-only PyTorch dependencies are installed in
the training Pods; the dataset is about 11 MiB compressed. No GPU is requested.
Run outputs are stored under `s3://<COSI bucket>/runs/mnist/<run-id>/`;
cached inputs may refer to an earlier run. Accuracy and confusion matrices are
recorded in ML Metadata as artifact metadata. Model weights and prediction JSON
can be downloaded through the UI. Inline previews require separate generated
preview files, which this example does not provide for every artifact.

## Rebuilding

Install Argo Workflows and wait for its CRDs/controller before installing
Kubeflow.

The Argo controller has no default artifact repository. Workflows in `kubeflow`
use the namespace's `artifact-repositories` ConfigMap; workflows in other
namespaces must configure their own `artifactRepositoryRef` and credentials and
do not inherit access to Kubeflow's bucket. Enabling only `argo-workflows`
installs no Kubeflow storage dependencies.

### Importing Kubeflow manifests

`scripts/import-upstream.py` imports upstream KFP 2.18.0 with its PostgreSQL
patches. It strips Argo resources (owned by its independent Helm release), demo dependencies and Namespace
resources, configures CNPG/COSI and adapts IPv6 listeners. YAML CRDs retain their
upstream schemas and Helm retention annotations. Other resources are written
as individual indented YAML files under `chart/files/resources/<name>-<kind>.yaml`.
Helm reads those files as data without `tpl`, preserving embedded Argo template
delimiters. The importer removes stale YAML files from that generated directory.

```sh
python3 scripts/import-upstream.py /path/to/pipelines-2.18.0
make check
```

For offline re-import, pass `--native-manifest` and `--cluster-manifest` with
previously rendered, unmodified upstream native and cluster overlays. This avoids
re-fetching Argo's repository on each render. Never hand-edit generated resources
without reflecting the change in the importer.

## Validation and release

```sh
make check    # Go chart tests, COSI adapter test, helm lint and default render
make render   # .build/rendered.yaml with tests/testdata/in-cluster.yaml
```

Tags `vMAJOR.MINOR.PATCH` publish the chart through the shared Codemowers
`helm-chart` workflow; the tag sets the chart version.

Upstream references: [Kubernetes-native deployment](https://www.kubeflow.org/docs/components/pipelines/operator-guides/installation/),
[native-mode argument](https://github.com/kubeflow/pipelines/blob/2.18.0/manifests/kustomize/env/cert-manager/platform-agnostic-k8s-native/patches/deployment.yaml),
[native pipeline storage and status updates](https://github.com/kubeflow/pipelines/blob/2.18.0/backend/src/apiserver/storage/pipeline_store_kubernetes.go),
and [validation actions](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/#validation-actions).
