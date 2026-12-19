# Copyright 2026 Codemowers OÜ
# SPDX-License-Identifier: Apache-2.0

.PHONY: check test render

check: test
	helm lint chart --strict
	helm template release chart --namespace chart-review >/dev/null

test:
	@test -z "$$(gofmt -l tests)" || { gofmt -l tests; exit 1; }
	cd tests && go vet ./... && go test -count=1 ./...

render:
	@mkdir -p .build
	helm template kubeflow chart --namespace kubeflow -f tests/testdata/in-cluster.yaml --include-crds > .build/rendered.yaml
