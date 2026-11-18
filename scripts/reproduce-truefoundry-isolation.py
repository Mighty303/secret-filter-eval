#!/usr/bin/env python3
"""Verify two installation profiles concurrently against the real gateway."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from secret_filter.workbench.connection import credentials


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', required=True, help='Create/reuse two installation-owned model pairs and send real gateway requests.')
    parser.add_argument('--python', default=str(ROOT / '.venv/bin/python'))
    args = parser.parse_args()
    host, token = credentials()  # Test driver only; the browser worker needs no CLI login.
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output = ROOT / 'output/frameworks/truefoundry' / ('isolation-check-' + stamp)
    output.mkdir(parents=True)
    def run(item):
        name, port = item
        directory = output / name
        directory.mkdir()
        profiles = ROOT / 'output/isolation-check-profiles' / name
        payload = dict(options=dict(base_url=host+'/api/llm', mock_port=port, key_ids=['K10'], scenario='all'),
                       credential=token, automatic_connection=True)
        code = ('import json,sys; from pathlib import Path; from secret_filter.workbench.gateway import worker_gateway; '
                'raise SystemExit(worker_gateway(Path(sys.argv[1]),json.load(sys.stdin)))')
        process = subprocess.run([args.python, '-c', code, str(directory)], cwd=ROOT,
                                 env={**os.environ, 'SECRET_FILTER_PROFILE_DIR': str(profiles)},
                                 input=json.dumps(payload), capture_output=True, text=True)
        print(name + ':\n' + (process.stdout + process.stderr).replace(token, '[AUTH_CREDENTIAL_REMOVED]'), flush=True)
        if process.returncode:
            raise RuntimeError(name + ' failed; inspect ' + str(directory))
        report = json.loads((directory / 'result.json').read_text())
        redacted = [r for r in report['results'] if r['result']=='redacted']
        assert report['passed'] and report['run_count']==9 and redacted
        return dict(profile=name, directory=report['directory'], runs=9,
                    control_model=report['manifest']['gateway']['control_model'],
                    redaction_model=report['manifest']['gateway']['redact_model'], redacted_channels=len(redacted))
    with ThreadPoolExecutor(2) as pool:
        reports = list(pool.map(run, [('laptop-a',18099), ('laptop-b',18109)]))
    assert reports[0]['control_model'] != reports[1]['control_model']
    (output / 'summary.json').write_text(json.dumps(dict(passed=True, profiles=reports), indent=2)+'\n')
    print('Both profiles completed 9/9 runs. Saved:', output / 'summary.json')

if __name__ == '__main__':
    main()
