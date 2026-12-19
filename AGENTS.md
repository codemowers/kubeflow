# Project conventions

- Helm chart for standalone Kubeflow Pipelines in Kubernetes-native mode.
  `scripts/import-upstream.py` generates `chart/crds` and `chart/templates/upstream`
  from the pinned `upstream/pipelines` submodule. Never commit them.
- Opinionated dependencies: the database is CloudNativePG only, artifact storage
  is COSI v1alpha2 only (one `BucketClaim` and `BucketAccess`, credentials
  converted by `chart/files/cosi-credentials.sh`). Do not add MySQL, MinIO,
  static credentials or other backends.
- This is a public repository: no cluster names, internal hostnames or
  organization-specific wording.
- Never render Namespace resources. Install into namespace `kubeflow`; upstream
  manifests pin it.
- Argo Workflows, CloudNativePG, cert-manager and the COSI driver are installed separately.
- CI steps live in `.github/workflows/chart.yaml`; run the same commands locally.
