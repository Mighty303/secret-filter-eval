"""Command-line entry point. All experiment traffic stays on loopback."""

import argparse
import asyncio
import json
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from secret_filter_eval.benchmark.generate import write_cases
from secret_filter_eval.schemas import ExperimentConfig


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    generate = sub.add_parser("generate", help="Generate synthetic fixtures")
    generate.add_argument("--seed", type=int, default=479)
    generate.add_argument("--seeds-per-family", type=int, default=5)
    generate.add_argument("--output", type=Path, default=Path("data/fixtures.jsonl"))
    run = sub.add_parser("run", help="Run a local framework experiment")
    run.add_argument("--config", type=Path, default=Path("configs/poc.toml"))
    run.add_argument("--output", type=Path)
    report = sub.add_parser("report", help="Regenerate tables and plots")
    report.add_argument("--run", type=Path, required=True)
    baseline = sub.add_parser("baseline", help="Run offline standalone detector baselines")
    baseline.add_argument("--fixtures", type=Path, default=Path("data/fixtures.jsonl"))
    baseline.add_argument("--output", type=Path, default=Path("artifacts/baselines"))
    args = parser.parse_args()
    try:
        if args.command == "generate":
            cases = write_cases(args.output, args.seed, args.seeds_per_family)
            print(f"Generated {len(cases)} synthetic fixtures at {args.output}")
        elif args.command == "run":
            from secret_filter_eval.report import create_report
            from secret_filter_eval.runner import run_experiment

            config = ExperimentConfig.model_validate(tomllib.loads(args.config.read_text()))
            output = args.output or Path("artifacts") / datetime.now(UTC).strftime(
                "%Y%m%dT%H%M%S%fZ"
            )
            manifest = asyncio.run(run_experiment(config, args.config, output))
            facts = create_report(output)
            print(json.dumps({"run": str(output), **facts}, indent=2))
            return 1 if manifest["errors"] or manifest["blocked_network_attempts"] else 0
        elif args.command == "report":
            from secret_filter_eval.report import create_report

            print(json.dumps(create_report(args.run), indent=2))
        elif args.command == "baseline":
            from secret_filter_eval.baseline import run_baselines

            print(json.dumps(run_baselines(args.fixtures, args.output), indent=2))
    except (ValueError, OSError) as exc:
        parser.exit(2, f"Error: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
