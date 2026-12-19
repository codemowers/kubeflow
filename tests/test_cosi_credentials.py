# Copyright 2026 Codemowers OÜ
# SPDX-License-Identifier: Apache-2.0
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'chart/files/cosi-credentials.sh'


@unittest.skipUnless(shutil.which('jq'), 'jq is required by the adapter image')
class COSIConversionTests(unittest.TestCase):
    def run_sync(self, endpoint, access='example-access', region='us-east-1', invalid=False, protocol='S3', addressing='path'):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            projected = root / 'cosi'
            projected.mkdir()
            revision = projected / '..revision-1'
            revision.mkdir()
            fields = {
                'COSI_PROTOCOL': protocol, 'BUCKET_NAME': 'bucket-example',
                'AWS_ENDPOINT_URL': endpoint, 'AWS_DEFAULT_REGION': region,
                'AWS_S3_ADDRESSING_STYLE': addressing,
                'AWS_ACCESS_KEY_ID': access, 'AWS_SECRET_ACCESS_KEY': 'example-secret',
            }
            for key, value in fields.items():
                if value is not None:
                    (revision / key).write_text(value)
            (projected / '..data').symlink_to(revision.name)
            # Decoy files must never be read instead of the selected revision.
            (projected / 'AWS_ACCESS_KEY_ID').write_text('wrong-revision')
            client = root / 'kubectl'
            client.write_text('''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
pos = args.index('patch')
patch = json.loads(sys.stdin.read() if '--patch-file=/dev/stdin' in args else args[args.index('-p')+1])
with open(os.environ['PATCH_LOG'], 'a') as out:
    out.write(json.dumps({'kind': args[pos+1], 'name': args[pos+2], 'patch': patch})+'\\n')
''')
            client.chmod(0o755)
            log = root / 'patches.jsonl'
            result = subprocess.run(['sh', str(SCRIPT), 'once'], text=True, capture_output=True,
                                    env=dict(os.environ, PATH=str(root)+os.pathsep+os.environ['PATH'],
                                             POD_NAMESPACE='kubeflow', COSI_CREDENTIALS_DIR=str(projected),
                                             PATCH_LOG=str(log)))
            if invalid:
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(log.exists(), 'invalid input must not publish credentials')
                return
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('example-secret', result.stdout+result.stderr)
            return {(p['kind'], p['name']): p['patch'] for p in
                    (json.loads(line) for line in log.read_text().splitlines())}

    def test_rgws_dynamic_bucket_and_credentials(self):
        patches = self.run_sync('http://172.31.253.12:7480')
        secret = patches['secret', 'mlpipeline-minio-artifact']['data']
        decoded = {k: base64.b64decode(v).decode() for k, v in secret.items()}
        self.assertEqual(decoded, {'accesskey': 'example-access', 'secretkey': 'example-secret',
                                  'host': '172.31.253.12', 'port': '7480',
                                  'secure': 'false', 'region': 'us-east-1'})
        install = patches['configmap', 'pipeline-install-config']['data']
        self.assertEqual(install['bucketName'], 'bucket-example')
        self.assertEqual(install['defaultPipelineRoot'], 's3://bucket-example/runs')
        launcher = patches['configmap', 'kfp-launcher']['data']
        provider = json.loads(launcher['providers'])['s3']['default']
        self.assertEqual(provider['endpoint'], '172.31.253.12:7480')
        self.assertTrue(provider['disableSSL'])
        self.assertEqual(provider['credentials']['secretRef']['secretName'], 'mlpipeline-minio-artifact')
        repo = json.loads(patches['configmap', 'artifact-repositories']['data']['default-v1'])
        self.assertEqual(repo['s3']['bucket'], 'bucket-example')
        self.assertEqual(repo['s3']['accessKeySecret']['key'], 'accesskey')
        self.assertIn('{{workflow.namespace}}', repo['s3']['keyFormat'])
        for (kind, _), patch in patches.items():
            if kind == 'configmap':
                self.assertNotIn('example-access', json.dumps(patch))
                self.assertNotIn('example-secret', json.dumps(patch))

    def test_https_defaults_and_rotation_rollout(self):
        first = self.run_sync('https://rgw.example.test')
        second = self.run_sync('https://rgw.example.test', access='rotated-example-access')
        secret = first['secret', 'mlpipeline-minio-artifact']['data']
        self.assertEqual(base64.b64decode(secret['port']).decode(), '443')
        repo = json.loads(first['configmap', 'artifact-repositories']['data']['default-v1'])
        self.assertFalse(repo['s3']['insecure'])
        for deployment in ['ml-pipeline', 'ml-pipeline-ui']:
            a = first['deployment', deployment]['spec']['template']['metadata']['annotations']
            b = second['deployment', deployment]['spec']['template']['metadata']['annotations']
            self.assertNotEqual(a, b, 'rotated credentials must restart API/UI')

    def test_missing_keys_publish_nothing(self):
        self.run_sync('http://172.31.253.12:7480', access=None, invalid=True)

    def test_incomplete_or_incompatible_secrets_publish_nothing(self):
        for fields in [dict(protocol='Swift'), dict(addressing='virtual'),
                       dict(region=''), dict(endpoint='https://rgw.test/unsupported/path')]:
            with self.subTest(fields=fields):
                endpoint = fields.pop('endpoint', 'https://rgw.test')
                self.run_sync(endpoint, invalid=True, **fields)

    def test_region_is_preserved_and_unchanged_input_does_not_roll(self):
        first = self.run_sync('http://minio.minio.svc:9000', region='example-1')
        second = self.run_sync('http://minio.minio.svc:9000', region='example-1')
        self.assertEqual(first, second)
        secret = first['secret', 'mlpipeline-minio-artifact']['data']
        self.assertEqual(base64.b64decode(secret['region']).decode(), 'example-1')


if __name__ == '__main__':
    unittest.main()
