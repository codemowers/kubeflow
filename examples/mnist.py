# Copyright 2026 Codemowers OÜ
# SPDX-License-Identifier: Apache-2.0
"""Compile an MNIST CNN workflow into Kubernetes Pipeline/PipelineVersion resources.

python3 -m pip install kfp==2.18.0
python3 kubeflow/examples/mnist.py
"""
from pathlib import Path
import tempfile

from kfp import compiler, dsl
import yaml


def digit_model():
    import torch
    return torch.nn.Sequential(
        torch.nn.Conv2d(1, 16, 3, padding=1), torch.nn.ReLU(), torch.nn.MaxPool2d(2),
        torch.nn.Conv2d(16, 32, 3, padding=1), torch.nn.ReLU(), torch.nn.MaxPool2d(2),
        torch.nn.Flatten(), torch.nn.Linear(32 * 7 * 7, 10))


@dsl.component(base_image='python:3.12-slim', packages_to_install=['numpy==2.3.4'])
def prepare(dataset: dsl.Output[dsl.Dataset]):
    import gzip
    import hashlib
    import urllib.request
    import numpy as np

    files = {
        'train_images': ('train-images-idx3-ubyte.gz', 'f68b3c2dcbeaaa9fbdd348bbdeb94873', 16, 60000),
        'train_labels': ('train-labels-idx1-ubyte.gz', 'd53e105ee54ea40749a09fcbcd1e9432', 8, 60000),
        'test_images': ('t10k-images-idx3-ubyte.gz', '9fb629c4189551a2d022fa330f9573f3', 16, 10000),
        'test_labels': ('t10k-labels-idx1-ubyte.gz', 'ec29112dd5afa0611ce80d1b7f02629c', 8, 10000),
    }
    arrays = {}
    for key, (filename, checksum, offset, count) in files.items():
        with urllib.request.urlopen('https://storage.googleapis.com/cvdf-datasets/mnist/' + filename, timeout=120) as response:
            content = response.read()
        if hashlib.md5(content, usedforsecurity=False).hexdigest() != checksum:
            raise ValueError('MNIST checksum mismatch: ' + filename)
        values = np.frombuffer(gzip.decompress(content), dtype=np.uint8, offset=offset)
        arrays[key] = values.reshape(count, 28, 28) if key.endswith('images') else values
        if len(arrays[key]) != count:
            raise ValueError('Unexpected MNIST record count: ' + filename)
    with open(dataset.path, 'wb') as output:
        np.savez_compressed(output, **arrays)
    dataset.metadata.update(source='MNIST', train_examples=60000, test_examples=10000)


@dsl.component(base_image='python:3.12-slim',
               packages_to_install=['numpy==2.3.4', 'torch==2.9.1+cpu'],
               pip_index_urls=['https://pypi.org/simple', 'https://download.pytorch.org/whl/cpu'],
               additional_funcs=[digit_model])
def train(dataset: dsl.Input[dsl.Dataset], model: dsl.Output[dsl.Model],
          metrics: dsl.Output[dsl.Metrics], epochs: int, learning_rate: float,
          batch_size: int, seed: int):
    import numpy as np
    import torch
    from torch.utils.data import DataLoader, TensorDataset

    if epochs < 1 or batch_size < 1 or learning_rate <= 0:
        raise ValueError('epochs, batch_size and learning_rate must be positive')
    torch.manual_seed(seed)
    torch.set_num_threads(2)
    with np.load(dataset.path) as data:
        images = torch.from_numpy(data['train_images'].copy()).unsqueeze(1).float() / 255
        labels = torch.from_numpy(data['train_labels'].copy()).long()
    order = torch.randperm(len(images))
    validation, training = order[:5000], order[5000:]
    loader = DataLoader(TensorDataset(images[training], labels[training]), batch_size=batch_size, shuffle=True)
    network = digit_model()
    optimizer = torch.optim.Adam(network.parameters(), lr=learning_rate)
    loss_fn = torch.nn.CrossEntropyLoss()
    for epoch in range(epochs):
        network.train()
        for inputs, targets in loader:
            optimizer.zero_grad()
            loss = loss_fn(network(inputs), targets)
            loss.backward()
            optimizer.step()
        network.eval()
        with torch.no_grad():
            predicted = torch.cat([network(batch).argmax(1) for batch in images[validation].split(batch_size)])
            accuracy = (predicted == labels[validation]).float().mean().item()
        print(f'epoch={epoch + 1} validation_accuracy={accuracy:.5f}', flush=True)
        metrics.log_metric('validation_accuracy', accuracy)
    torch.save(network.state_dict(), model.path)
    model.metadata.update(framework='pytorch', architecture='mnist-cnn-v1', epochs=epochs, seed=seed)


@dsl.component(base_image='python:3.12-slim',
               packages_to_install=['numpy==2.3.4', 'torch==2.9.1+cpu'],
               pip_index_urls=['https://pypi.org/simple', 'https://download.pytorch.org/whl/cpu'],
               additional_funcs=[digit_model])
def evaluate(dataset: dsl.Input[dsl.Dataset], model: dsl.Input[dsl.Model],
             metrics: dsl.Output[dsl.Metrics], confusion: dsl.Output[dsl.ClassificationMetrics],
             predictions: dsl.Output[dsl.Artifact], minimum_accuracy: float):
    import json
    import numpy as np
    import torch

    if not 0 <= minimum_accuracy <= 1:
        raise ValueError('minimum_accuracy must be between zero and one')
    torch.set_num_threads(2)
    network = digit_model()
    network.load_state_dict(torch.load(model.path, map_location='cpu', weights_only=True))
    network.eval()
    with np.load(dataset.path) as data:
        images = torch.from_numpy(data['test_images'].copy()).unsqueeze(1).float() / 255
        labels = torch.from_numpy(data['test_labels'].copy()).long()
    with torch.no_grad():
        predicted = torch.cat([network(batch).argmax(1) for batch in images.split(128)])
    accuracy = (predicted == labels).float().mean().item()
    metrics.log_metric('test_accuracy', accuracy)
    matrix = torch.bincount(labels * 10 + predicted, minlength=100).reshape(10, 10).tolist()
    confusion.log_confusion_matrix([str(n) for n in range(10)], matrix)
    with open(predictions.path, 'w') as output:
        json.dump([{'expected': int(labels[n]), 'predicted': int(predicted[n])} for n in range(25)], output)
    print(f'test_accuracy={accuracy:.5f}', flush=True)
    if accuracy < minimum_accuracy:
        raise RuntimeError(f'Test accuracy {accuracy:.5f} is below {minimum_accuracy:.5f}')


@dsl.pipeline(name='mnist', description='Train and evaluate a CPU CNN for handwritten digits.')
def mnist(epochs: int = 3, learning_rate: float = 0.001, batch_size: int = 128,
          seed: int = 42, minimum_accuracy: float = 0.98):
    data = prepare()
    training = train(dataset=data.outputs['dataset'], epochs=epochs, learning_rate=learning_rate,
                     batch_size=batch_size, seed=seed)
    evaluation = evaluate(dataset=data.outputs['dataset'], model=training.outputs['model'],
                          minimum_accuracy=minimum_accuracy)
    for task in [data, training, evaluation]:
        task.set_cpu_request('1').set_cpu_limit('2').set_memory_request('512Mi').set_memory_limit('2Gi')
        task.set_env_variable('HOME', '/tmp').set_env_variable('PIP_CACHE_DIR', '/tmp/pip-cache')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temporary:
        output = Path(temporary) / 'mnist.yaml'
        compiler.Compiler().compile(mnist, str(output))
        specification = yaml.safe_load(output.read_text())
    resources = [
        {'apiVersion': 'pipelines.kubeflow.org/v2beta1', 'kind': 'Pipeline',
         'metadata': {'name': 'mnist', 'namespace': 'kubeflow'},
         'spec': {'displayName': 'MNIST digit recognition', 'defaultVersionName': 'v1'}},
        {'apiVersion': 'pipelines.kubeflow.org/v2beta1', 'kind': 'PipelineVersion',
         'metadata': {'name': 'mnist-v1', 'namespace': 'kubeflow'},
         'spec': {'pipelineName': 'mnist', 'versionName': 'v1', 'pipelineSpec': specification}},
    ]
    Path(__file__).with_suffix('.yaml').write_text(
        '# Copyright 2026 Codemowers OÜ\n# SPDX-License-Identifier: Apache-2.0\n\n'
        + yaml.safe_dump_all(resources, sort_keys=False))
