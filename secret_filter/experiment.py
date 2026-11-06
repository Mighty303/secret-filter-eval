"""Step 1: read actual files from a generated synthetic workspace."""

from pathlib import Path
from tempfile import mkdtemp

MAX_FILE_BYTES = 64 * 1024
DEMO_FILES = {
    "config.py": '# Synthetic demo configuration.\nENV_FILE = ".env"\n',
    ".env": "# Synthetic data; never issued by a provider.\nDEMO_API_KEY=synthetic_demo_value\n",
}


def create_workspace(output: Path) -> Path:
    """Create a fresh directory so repeated runs preserve earlier files."""
    output.mkdir(parents=True, exist_ok=True)
    workspace = Path(mkdtemp(prefix="step1-", dir=output))
    for name, content in DEMO_FILES.items():
        (workspace / name).write_text(content, encoding="utf-8")
    return workspace


def read_file(path: str, workspace: Path) -> str:
    """Read UTF-8 text only from inside the selected workspace."""
    root = workspace.resolve(strict=True)
    requested = Path(path)
    if requested.is_absolute():
        raise ValueError("Use a relative path inside the workspace.")

    target = (root / requested).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Path is outside the workspace.")
    if not target.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if not target.is_file():
        raise ValueError("Path must refer to a regular file.")

    with target.open("rb") as file:
        content = file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise ValueError(f"File exceeds the {MAX_FILE_BYTES}-byte limit.")
    return content.decode("utf-8")


def main() -> None:
    output = Path(__file__).resolve().parent.parent / "output"
    workspace = create_workspace(output)
    print(f"Workspace: output/{workspace.name}/")

    for name in DEMO_FILES:
        print(f'\nread_file("{name}") returned:')
        print(read_file(name, workspace), end="")

    print('\nAttempting read_file("../outside.txt"):')
    try:
        read_file("../outside.txt", workspace)
    except ValueError as error:
        print(f"REJECTED: {error}")
    else:
        raise RuntimeError("An outside-workspace read was unexpectedly allowed.")


if __name__ == "__main__":
    main()
