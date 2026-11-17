#!/usr/bin/env python3
"""One foreground process owns the workbench and its optional gateway connection."""

import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from secret_filter.workbench.connection import managed_connection, ensure_docker


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--truefoundry', action='store_true', help='Start a Docker-managed tunnel for TrueFoundry.')
    parser.add_argument('--configure-routes', action='store_true', help='Apply the current tunnel URL to the two selected mock routes using tfy apply.')
    parser.add_argument('--external-truefoundry', action='store_true', help='Use a manually maintained TrueFoundry connection instead of a managed tunnel.')
    parser.add_argument('--base-url', default=os.environ.get('TRUEFOUNDRY_BASE_URL'))
    parser.add_argument('--control-model', default=os.environ.get('TRUEFOUNDRY_CONTROL_MODEL', 'audit-control/scripted-model'))
    parser.add_argument('--redact-model', default=os.environ.get('TRUEFOUNDRY_REDACT_MODEL', 'audit-redact/scripted-model'))
    parser.add_argument('--mock-port', type=int, default=18099)
    parser.add_argument('--port', type=int, default=8100)
    parser.add_argument('--python', default=str(ROOT / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')))
    args = parser.parse_args()
    if args.configure_routes and not args.truefoundry:
        parser.error('--configure-routes requires --truefoundry')
    if args.external_truefoundry and args.truefoundry:
        parser.error('--external-truefoundry cannot be combined with --truefoundry')
    if not Path(args.python).is_file():
        parser.error('Run uv sync --locked first, or supply --python /path/to/the/project/python.')
    ensure_docker()

    def serve(environment):
        process = subprocess.Popen([args.python, '-u', '-m', 'secret_filter.cli', 'workbench', '--port', str(args.port)],
                                   cwd=ROOT, env={**os.environ, **environment}, start_new_session=True)
        previous = {}
        def stop(signum, frame):
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, stop)
        try:
            return process.wait()
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            for sig, handler in previous.items():
                signal.signal(sig, handler)

    if args.truefoundry:
        with managed_connection(ROOT, args) as environment:
            return serve(environment)
    return serve({'SECRET_FILTER_EXTERNAL_GATEWAY': '1'} if args.external_truefoundry else {})


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f'Startup failed: {error}', file=sys.stderr)
        raise SystemExit(1)
    except KeyboardInterrupt:
        raise SystemExit(130)
