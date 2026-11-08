"""Start the workbench server, or run one job as the worker subprocess."""

import argparse
from pathlib import Path

from secret_filter import ROOT
from secret_filter.workbench.server import SuiteServer
from secret_filter.workbench.worker import worker


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--worker", nargs="+", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        worker(Path(args.worker[0]), args.worker[1], args.worker[2:])
        return
    with SuiteServer(ROOT / "output", port=args.port) as server:
        print(f"Test suite: http://127.0.0.1:{server.server_port}", flush=True)
        print("Stop with Ctrl+C.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
