# Project conventions

- Helm chart for standalone Kubeflow Pipelines in Kubernetes-native mode. Upstream
  manifests live in `chart/templates/upstream` and are regenerated with
  `scripts/import-upstream.py`; do not hand-edit them without updating the importer.
- Opinionated dependencies: the database is CloudNativePG only, artifact storage
  is COSI v1alpha2 only (one `BucketClaim` and `BucketAccess`, credentials
  converted by `chart/files/cosi-credentials.sh`). Do not add MySQL, MinIO,
  static credentials or other backends.
- This is a public repository: no cluster names, internal hostnames or
  organization-specific wording.
- Never render Namespace resources. Install into namespace `kubeflow`; upstream
  manifests pin it.
- Argo Workflows, CloudNativePG, cert-manager and the COSI driver are installed separately.
- Run `make check` before committing.
