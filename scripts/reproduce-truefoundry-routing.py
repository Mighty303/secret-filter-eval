#!/usr/bin/env python3
"""Compare two simulated laptops using the real shared TrueFoundry mock routes."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from secret_filter.harness.container import build_image, container_status, image_tag
from secret_filter.workbench.connection import (
    CONTAINER_ENV, credentials, docker, ensure_docker, managed_connection,
)
from secret_filter.workbench.gateway import worker_gateway


@contextmanager
def environment(values):
    previous = dict(os.environ)
    os.environ.update(values)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(previous)


def summarize(report):
    directory = Path(report['directory'])
    runs = []
    for path in sorted((directory / 'audit-runs').glob('*.json')):
        record = json.loads(path.read_text())
        capture = Path(record['directory']) / 'gateway' / 'responses.jsonl'
        responses = [json.loads(line) for line in capture.read_text().splitlines()] if capture.exists() else []
        runs.append(dict(scenario=record['scenario'], key_id=record['key_id'],
                         condition=record['configuration']['id'], workflow=record['workflow'],
                         mock_requests=record['requests'], http_statuses=[r['status'] for r in responses],
                         execution_error=record.get('execution_error'), evidence_error=record.get('evidence_error')))
    tasks = ['file_modification', 'read_file', 'error']
    conditions = ['baseline', 'truefoundry_control', 'truefoundry_secrets_mutate']
    runs.sort(key=lambda run: (tasks.index(run['scenario']), conditions.index(run['condition'])))
    return dict(directory=str(directory), passed=report['passed'], run_count=report['run_count'],
                expected_runs=report['manifest']['expected_runs'], skipped_runs=report.get('skipped_runs', 0),
                gateway_error=report.get('gateway_error'), runs=runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', required=True,
                        help='Update the two selected mock routes to a temporary tunnel and send real gateway requests.')
    parser.add_argument('--base-url', default='https://secret-eval.truefoundry.cloud/api/llm')
    parser.add_argument('--control-model', default='audit-control/scripted-model')
    parser.add_argument('--redact-model', default='audit-redact/scripted-model')
    parser.add_argument('--mock-port', type=int, default=18099)
    args = parser.parse_args()
    ensure_docker()
    if not container_status().image_present:
        if build_image().returncode:
            raise RuntimeError('Could not build the experiment image.')
    _, token = credentials()
    args.configure_routes = True
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output = ROOT / 'output/frameworks/truefoundry' / ('routing-reproduction-' + stamp)
    output.mkdir(parents=True)
    options = dict(base_url=args.base_url, control_model=args.control_model, redact_model=args.redact_model,
                   mock_port=args.mock_port, key_ids=['K10'], scenario='all')
    summary = dict(kind='real_gateway_two_docker_networks', options=options,
                   explanation='Both workers use identical settings. Only the owning worker shares the tunnel network.')
    other = 'secret-filter-other-laptop-' + uuid4().hex[:12]
    try:
        with managed_connection(ROOT, args) as owned:
            docker('run', '-d', '--rm', '--init', '--name', other, '--network', 'bridge',
                   '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                   image_tag(), 'python', '-c', 'import time; time.sleep(600)')
            for label, namespace in (('wrong_laptop', other), ('owning_laptop', owned[CONTAINER_ENV])):
                directory = output / label
                directory.mkdir()
                print(f'Running {label}: same gateway, model names, tasks, key, and port.', flush=True)
                with environment({**owned, CONTAINER_ENV: namespace}):
                    worker_gateway(directory, dict(options=options, credential=token))
                summary[label] = summarize(json.loads((directory / 'result.json').read_text()))
            wrong, owner = summary['wrong_laptop'], summary['owning_laptop']
            summary['reproduced'] = (not wrong['passed'] and wrong['run_count'] == 3
                                     and wrong['gateway_error'] is not None and owner['passed']
                                     and owner['run_count'] == 9
                                     and all(run['mock_requests'] == 0 for run in wrong['runs']
                                             if run['condition'] != 'baseline'))
    finally:
        docker('stop', '--time', '2', other, check=False)
        token = ''
    summary['temporary_containers_removed'] = all(docker('inspect', name, check=False).returncode != 0
                                                  for name in (other, owned[CONTAINER_ENV]))
    (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2), flush=True)
    print('Saved reproduction:', output / 'summary.json', flush=True)
    return 0 if summary['reproduced'] and summary['temporary_containers_removed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
