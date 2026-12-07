"""Replace absolute home-directory paths with paths relative to the repository folder.

/Users/<name>/<anything>/secret-filter-eval/output/... becomes secret-filter-eval/output/...
Checkouts saved under another folder name (for example .../CMPT 479/project/) are
handled the same way when that name is passed with --root-name.

Dry run by default; add --write to change files.

    .venv/bin/python scripts/redact-paths.py
    .venv/bin/python scripts/redact-paths.py --write
"""

import argparse
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TEXT_SUFFIXES = {".json", ".jsonl", ".csv", ".txt", ".log", ".md", ".ipynb", ".html", ".py", ".env"}
STOP = r'"\\\n,'  # characters that never occur inside a path in our JSON and CSV files


def pattern(root_names: list[str]) -> re.Pattern:
    names = "|".join(re.escape(name) for name in root_names)
    # /Users/<name>/... or /home/<name>/..., up to the first folder named like the repo.
    return re.compile(rf'(?:/Users|/home)/[^/{STOP}]+/(?:[^{STOP}]*?/)?(?:{names})(?=/|["\\\n,]|$)')


# A gateway can redact part of a path (".../CMPT 479/***REDACTED***-7qq..."), cutting
# off the repository folder name. Drop the home-directory part up to the marker.
CUT = re.compile(rf'(?:/Users|/home)/[^/{STOP}]+/[^{STOP}]*?(?=\*\*\*REDACTED|\[REDACTED)')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", default=["results", "docs", "process_results"],
                        help="Files or folders to scan, relative to the repository (default: results docs process_results).")
    parser.add_argument("--root-name", action="append", default=["secret-filter-eval", "project"],
                        help="Folder names that mark the repository root (default: secret-filter-eval, project).")
    parser.add_argument("--write", action="store_true", help="Rewrite the files. Without it, only report.")
    args = parser.parse_args()

    regex = pattern(args.root_name)
    leftover = re.compile(r"(?:/Users|/home)/[^/\s\"\\]+")
    changed = replaced = 0
    leftovers = set()
    for target in args.paths:
        base = (REPO / target)
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())
        for path in files:
            if path.suffix not in TEXT_SUFFIXES:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            new, count = regex.subn("secret-filter-eval", text)
            new, cut = CUT.subn("", new)
            count += cut
            leftovers.update(f"{path.relative_to(REPO)}: {m}" for m in leftover.findall(new))
            if count:
                changed += 1
                replaced += count
                if args.write:
                    path.write_text(new, encoding="utf-8")
    verb = "Rewrote" if args.write else "Would rewrite"
    print(f"{verb} {replaced} paths in {changed} files.")
    if leftovers:
        print(f"{len(leftovers)} home-directory paths are left (outside a repository folder):")
        for item in sorted(leftovers)[:20]:
            print("  " + item)


if __name__ == "__main__":
    main()
