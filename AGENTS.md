# Project conventions

- Helm chart for standalone Kubeflow Pipelines in Kubernetes-native mode. Upstream
  manifests live in `chart/files/resources` and are regenerated with
  `scripts/import-upstream.py`; do not hand-edit them without updating the importer.
- Artifact storage is COSI v1alpha2 only: one `BucketClaim` and `BucketAccess`,
  credentials converted by `chart/files/cosi-credentials.sh`. No MinIO, s3-operator,
  static credentials or bundled object store.
- Never render Namespace resources. Install into namespace `kubeflow`; upstream
  manifests pin it.
- Argo Workflows and CloudNativePG are installed independently by the platform.
- Admission policies need a non-empty `kubernetes.io/description`.
- Run `make check` before committing.
