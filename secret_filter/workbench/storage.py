"""Carry the latest legacy exports into the framework that produced them."""

import json
from pathlib import Path
import shutil

from secret_filter.workbench.frameworks import FRAMEWORK_REGISTRY


def import_legacy_results(output: Path) -> None:
    for pointer_name in ("audit-result.json", "truefoundry-result.json", "live-result.json"):
        try:
            source = Path(json.loads((output / pointer_name).read_text())["directory"]).resolve()
            if (source == output.resolve() or not source.is_relative_to(output.resolve())
                    or source.is_relative_to((output / "frameworks").resolve())):
                continue
            filename = "result.json" if pointer_name == "live-result.json" else "report.json"
            report = json.loads((source / filename).read_text())
            if pointer_name == "live-result.json":
                name = report["options"]["framework"]
            elif "gateway" in report["manifest"]:
                name = report["manifest"]["gateway"].get("framework", "truefoundry")
            else:
                names = {item["framework"] for item in report["manifest"]["configurations"]}
                if len(names) != 1:
                    continue
                name = names.pop()
            if name not in FRAMEWORK_REGISTRY:
                continue
            namespace = output / "frameworks" / name
            pointer = namespace / pointer_name
            if pointer.exists():
                continue
            target = namespace / source.name
            if not target.exists():
                shutil.copytree(source, target, symlinks=True)
                report["directory"] = str(target.resolve())
                (target / filename).write_text(json.dumps(report, indent=2) + "\n")
            copied = json.loads((target / filename).read_text())
            if copied.get("directory") != str(target.resolve()):
                continue
            pointer.write_text(json.dumps({"directory": str(target.resolve())}) + "\n")
            if name == "truefoundry" and not (namespace / "truefoundry-result.json").exists():
                (namespace / "truefoundry-result.json").write_text(pointer.read_text())
        except (OSError, ValueError, KeyError, TypeError):
            # Old or incomplete pointers cannot select a different framework.
            continue
