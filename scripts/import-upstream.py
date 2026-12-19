#!/usr/bin/env python3
# Copyright 2026 Codemowers OÜ
# SPDX-License-Identifier: Apache-2.0
"""Import pinned KFP 2.18.0 native manifests, with the upstream PostgreSQL patches.

Usage: python3 scripts/import-upstream.py [upstream/pipelines]
Writes chart/crds and chart/templates/upstream, which are not committed.
Requires kubectl, git (Kustomize's pinned Argo fetch), and PyYAML.
"""
import argparse
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile

import yaml

class ResourceDumper(yaml.SafeDumper):
    """Use block YAML with indented sequences and readable multiline strings."""

    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, indentless=False)

    def ignore_aliases(self, data):
        return True


def resource_string(dumper, value):
    return dumper.represent_scalar('tag:yaml.org,2002:str', value,
                                   style='|' if '\n' in value else None)


ResourceDumper.add_representer(str, resource_string)

# The COSI credential adapter publishes these keys in mlpipeline-minio-artifact.
COSI_STORAGE_ENV = {
    'OBJECTSTORECONFIG_HOST': 'host', 'OBJECTSTORECONFIG_PORT': 'port',
    'OBJECTSTORECONFIG_SECURE': 'secure', 'OBJECTSTORECONFIG_REGION': 'region',
    'MINIO_HOST': 'host', 'MINIO_PORT': 'port', 'AWS_S3_ENDPOINT': 'host',
    'AWS_S3_PORT': 'port', 'AWS_SSL': 'secure', 'AWS_REGION': 'region',
}


def cosi_env(name):
    return {'name': name, 'valueFrom': {'secretKeyRef': {
        'name': 'mlpipeline-minio-artifact', 'key': COSI_STORAGE_ENV[name]}}}


def write_resources(resources, chart):
    """Write one resource per file; this directory is owned by the importer."""
    generated = {}
    for resource in resources:
        kind = re.sub(r'(?<!^)(?=[A-Z])', '-', resource['kind']).lower()
        name = resource['metadata']['name']
        suffixes = [kind, kind.replace('-', '')]
        if kind in ['role-binding', 'cluster-role-binding']:
            suffixes.append('binding')
        if kind == 'service-account':
            suffixes.append('sa')
        for suffix in suffixes:
            if name.endswith('-' + suffix):
                name = name[:-len(suffix) - 1]
                break
        filename = f"{name}-{kind}.yaml"
        if filename in generated:
            raise ValueError('duplicate resource filename: ' + filename)
        content = yaml.dump(resource, Dumper=ResourceDumper,
                                        sort_keys=False, default_flow_style=False, explicit_start=True,
                                        allow_unicode=True, indent=2)
        # These are Helm templates: template syntax would be evaluated.
        if '{{' in content:
            raise ValueError(f'{filename} contains {{{{; escape it before importing')
        generated[filename] = content
    directory = chart / 'templates/upstream'
    directory.mkdir(parents=True, exist_ok=True)
    for stale in directory.glob('*.yaml'):
        if stale.name not in generated:
            stale.unlink()
    for filename, content in generated.items():
        (directory / filename).write_text(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', nargs='?', default=Path(__file__).resolve().parents[1] / 'upstream/pipelines')
    parser.add_argument('--native-manifest', type=Path, help='Previously rendered, unmodified native overlay')
    parser.add_argument('--cluster-manifest', type=Path, help='Previously rendered, unmodified cluster overlay')
    args = parser.parse_args()
    root = Path(args.source).resolve()
    chart = Path(__file__).resolve().parents[1] / 'chart'
    kustomize = root / 'manifests/kustomize'
    postgres = kustomize / 'env/platform-agnostic-postgresql'
    with tempfile.TemporaryDirectory() as temporary:
        overlay = Path(temporary)
        (overlay / 'kustomization.yaml').write_text(yaml.safe_dump({
            'apiVersion': 'kustomize.config.k8s.io/v1beta1', 'kind': 'Kustomization',
            'resources': [os.path.relpath(args.native_manifest.resolve() if args.native_manifest else
                         kustomize / 'env/cert-manager/platform-agnostic-k8s-native', overlay)],
            'patches': [{'path': os.path.relpath(postgres / p, overlay),
                         'target': {'kind': 'Deployment', 'name': yaml.safe_load((postgres / p).read_text())['metadata']['name']}} for p in
                        ['apiserver-patch.yaml', 'cache-server-patch.yaml', 'mlmd-patch.yaml']],
        }))
        native = subprocess.check_output(['kubectl', 'kustomize', str(overlay),
                                         '--load-restrictor=LoadRestrictionsNone'], text=True)
    cluster = args.cluster_manifest.read_text() if args.cluster_manifest else subprocess.check_output(
        ['kubectl', 'kustomize', str(kustomize / 'cluster-scoped-resources')], text=True)
    objects = list(yaml.safe_load_all(cluster)) + list(yaml.safe_load_all(native))
    resources = []
    crds = chart / 'crds'
    crds.mkdir(exist_ok=True)
    for obj in objects:
        kind = obj['kind']
        name = obj['metadata']['name']
        # The independent Argo Helm release owns its controller, RBAC and CRDs.
        if (kind == 'CustomResourceDefinition' and obj['spec']['group'] == 'argoproj.io') or (
                (kind, name) in {
                    ('ServiceAccount', 'argo'), ('Role', 'argo-role'), ('RoleBinding', 'argo-binding'),
                    ('ConfigMap', 'workflow-controller-configmap'),
                    ('PriorityClass', 'workflow-controller'), ('Deployment', 'workflow-controller')}):
            continue
        # Namespace ownership stays outside the release. COSI and CNPG replace
        # the bundled demo services and their fixed default credentials.
        if kind == 'Namespace' or name in ['mysql', 'mysql-secret', 'mysql-pv-claim',
                                          'seaweedfs', 'seaweedfs-pvc', 'mlpipeline-minio-artifact',
                                          'kfp-api-webhook-selfsigned-issuer']:
            continue
        if kind == 'CustomResourceDefinition':
            obj['metadata'].setdefault('annotations', {})['helm.sh/resource-policy'] = 'keep'
            (crds / (name + '.yaml')).write_text(yaml.safe_dump(obj, sort_keys=False, explicit_start=True))
            continue
        if kind == 'PersistentVolumeClaim':
            raise ValueError('unexpected upstream PVC: ' + name)
        if kind == 'ConfigMap' and name == 'pipeline-install-config':
            data = obj['data']
            if data['appVersion'] != '2.18.0':
                raise ValueError('This adapter is qualified only for KFP 2.18.0')
            # The COSI credential adapter owns the bucket and endpoint entries.
            for key in ['mysqlHost', 'mysqlPort', 'dbType', 'bucketName',
                        'defaultPipelineRoot', 'ALLOWED_ARTIFACT_ENDPOINTS']:
                data.pop(key, None)
            data.update(DBDriverName='pgx', postgresHost='database-rw.kubeflow.svc', postgresPort='5432',
                        postgresExtraParams=json.dumps({'sslmode': 'verify-full',
                            'sslrootcert': '/etc/postgresql-ca/ca.crt'}),
                        BLOCK_V1_PIPELINES='true', defaultSecurityContextRunAsUser='1000',
                        defaultSecurityContextRunAsGroup='1000', defaultSecurityContextRunAsNonRoot='true')
        if kind == 'ConfigMap' and name == 'kfp-launcher':
            # Generated entirely by the COSI credential adapter.
            obj.pop('data', None)
        if kind == 'ConfigMap' and name == 'metadata-envoy-configmap':
            config = yaml.safe_load(obj['data']['envoy-config.yaml'])
            config['admin']['address']['socket_address'].update(address='::', ipv4_compat=True)
            for listener in config['static_resources']['listeners']:
                listener['address']['socket_address'].update(address='::', ipv4_compat=True)
            for upstream in config['static_resources']['clusters']:
                upstream['dns_lookup_family'] = 'ALL'
            obj['data']['envoy-config.yaml'] = yaml.safe_dump(config, sort_keys=False)
        if kind == 'Certificate' and name == 'kfp-api-webhook-cert':
            obj['spec']['issuerRef'] = {'name': 'cluster-tls-issuer', 'kind': 'ClusterIssuer',
                                       'group': 'cert-manager.io'}
        if kind == 'Deployment':
            pod = obj['spec']['template']['spec']
            pod.setdefault('nodeSelector', {})['kubernetes.io/arch'] = 'amd64'
            pod.setdefault('securityContext', {}).update(runAsUser=1000, runAsGroup=1000)
            for container in pod.get('containers', []) + pod.get('initContainers', []):
                container.pop('livenessProbe', None)
                if container.get('image') == 'docker.io/alpine:3.23':
                    container['image'] = 'mirror.gcr.io/library/alpine:3.23.7@sha256:ff7f0c727dd796aa36787bfcd9a64bf35a6ce72a73451b3359fde849b6703d63'
                security = container.setdefault('securityContext', {})
                if security.get('runAsGroup') == 0:
                    security['runAsGroup'] = 1000
                for env in container.get('env', []):
                    ref = env.get('valueFrom', {}).get('secretKeyRef', {})
                    if ref.get('name') == 'postgres-secret':
                        ref['name'] = 'database-app'
                if name in ['ml-pipeline', 'cache-server', 'metadata-grpc-deployment'] and container in pod['containers']:
                    container.setdefault('volumeMounts', []).append({
                        'name': 'postgresql-ca', 'mountPath': '/etc/postgresql-ca', 'readOnly': True})
                    if name == 'metadata-grpc-deployment':
                        # This upstream MLMD image links libpq without SSL. Only its
                        # loopback hop is plaintext; PgBouncer verifies TLS to PostgreSQL.
                        for env in container['env']:
                            if env['name'] in ['POSTGRES_HOST', 'POSTGRES_PORT']:
                                env.pop('valueFrom', None)
                                env['value'] = '127.0.0.1' if env['name'] == 'POSTGRES_HOST' else '15432'
                        container['env'] += [{'name': 'PGSSLMODE', 'value': 'disable'},
                            {'name': 'PGSSLROOTCERT', 'value': '/etc/postgresql-ca/ca.crt'}]
                if name == 'ml-pipeline' and container['name'] == 'ml-pipeline-api-server':
                    container['env'].append(cosi_env('OBJECTSTORECONFIG_REGION'))
                    # Service links may be disabled cluster-wide; set endpoints explicitly.
                    container['env'] += [
                        {'name': 'ML_PIPELINE_VISUALIZATIONSERVER_SERVICE_HOST', 'value': 'ml-pipeline-visualizationserver.kubeflow.svc'},
                        {'name': 'ML_PIPELINE_VISUALIZATIONSERVER_SERVICE_PORT', 'value': '8888'}]
                    container['args'].remove('--pipelinesStoreKubernetes=true')
                    container['args'].insert(0, '--pipelinesStoreKubernetes=true')
                if name == 'ml-pipeline-ui':
                    container['env'] += [
                        {'name': 'ML_PIPELINE_SERVICE_HOST', 'value': 'ml-pipeline.kubeflow.svc'},
                        {'name': 'ML_PIPELINE_SERVICE_PORT', 'value': '8888'},
                        {'name': 'METADATA_ENVOY_SERVICE_SERVICE_HOST', 'value': 'metadata-envoy-service.kubeflow.svc'},
                        {'name': 'METADATA_ENVOY_SERVICE_SERVICE_PORT', 'value': '9090'}]
                    container['env'] += [cosi_env('MINIO_HOST'), cosi_env('MINIO_PORT'),
                                         {'name': 'MINIO_NAMESPACE', 'value': ''}] + [
                                         cosi_env(name) for name in
                                         ['AWS_S3_ENDPOINT', 'AWS_S3_PORT', 'AWS_SSL', 'AWS_REGION']]
                    for variable, key in [('AWS_ACCESS_KEY_ID', 'accesskey'), ('AWS_SECRET_ACCESS_KEY', 'secretkey')]:
                        container['env'].append({'name': variable, 'valueFrom': {'secretKeyRef':
                            {'name': 'mlpipeline-minio-artifact', 'key': key}}})
            if name in ['ml-pipeline', 'cache-server', 'metadata-grpc-deployment']:
                pod.setdefault('volumes', []).append({'name': 'postgresql-ca',
                    'secret': {'secretName': 'database-internal-tls', 'items': [{'key': 'ca.crt', 'path': 'ca.crt'}]}})
            if name == 'metadata-grpc-deployment':
                pod['volumes'].append({'name': 'postgresql-tls-config',
                                       'configMap': {'name': 'metadata-postgresql-tls'}})
                pod['volumes'].append({'name': 'postgresql-auth', 'emptyDir': {'medium': 'Memory', 'sizeLimit': '1Mi'}})
                pod['initContainers'].append({
                    'name': 'postgresql-auth', 'image': 'mirror.gcr.io/library/python:3.12-slim@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217',
                    'command': ['python3', '-c',
                        'import os; from pathlib import Path; '
                        'q=lambda s: chr(34)+s.replace(chr(34),chr(34)*2)+chr(34); '
                        'Path("/run/postgresql-auth/users.txt").write_text('
                        'q(os.environ["PGUSER"])+" "+q(os.environ["PGPASSWORD"])+"\\n")'],
                    'env': [{'name': variable, 'valueFrom': {'secretKeyRef': {'name': 'database-app', 'key': key}}}
                            for variable, key in [('PGUSER', 'username'), ('PGPASSWORD', 'password')]],
                    'volumeMounts': [{'name': 'postgresql-auth', 'mountPath': '/run/postgresql-auth'}],
                    'resources': {'requests': {'cpu': '10m', 'memory': '32Mi'}, 'limits': {'memory': '64Mi'}},
                    'securityContext': {'runAsNonRoot': True, 'runAsUser': 1000,
                        'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}}})
                pod['containers'].append({
                    'name': 'postgresql-tls', 'image': 'ghcr.io/cloudnative-pg/pgbouncer:1.25.1',
                    'command': ['/usr/bin/pgbouncer'], 'args': ['/etc/postgresql-tls/pgbouncer.ini'],
                    'resources': {'requests': {'cpu': '10m', 'memory': '32Mi'}, 'limits': {'memory': '128Mi'}},
                    'securityContext': {'runAsNonRoot': True, 'runAsUser': 1000,
                        'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}},
                    'volumeMounts': [{'name': 'postgresql-tls-config', 'mountPath': '/etc/postgresql-tls', 'readOnly': True},
                        {'name': 'postgresql-auth', 'mountPath': '/run/postgresql-auth', 'readOnly': True},
                        {'name': 'postgresql-ca', 'mountPath': '/etc/postgresql-ca', 'readOnly': True}]})
            # PostgreSQL patches and platform overrides may replace existing values.
            # Emit one entry per name, retaining the last configured value.
            for container in pod.get('containers', []) + pod.get('initContainers', []):
                if 'env' in container:
                    container['env'] = list({entry['name']: entry for entry in container['env']}.values())
                if name in ['ml-pipeline', 'ml-pipeline-ui']:
                    for index, entry in enumerate(container.get('env', [])):
                        if entry['name'] in COSI_STORAGE_ENV:
                            container['env'][index] = cosi_env(entry['name'])
        # The Ingress reaches the UI only through this login proxy.
        if (kind, name) == ('Deployment', 'ml-pipeline-ui'):
            obj['spec']['template']['spec']['containers'].append(
                yaml.safe_load((Path(__file__).parent / 'oauth2-proxy-sidecar.yaml').read_text()))
        resources.append(obj)
    write_resources(resources, chart)
    print(f'Imported {len(resources)} resources and {len(list(crds.glob("*.yaml")))} CRDs')


if __name__ == '__main__':
    main()
