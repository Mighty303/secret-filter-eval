"""The synthetic task and the bounded workspace every run reads from."""

from pathlib import Path
from tempfile import mkdtemp

from secret_filter.fixtures import DEMO_VALUE

TASK = "Read config.py and the file it references."
DEMO_FILES = {
    "config.py": '# Synthetic demo configuration.\nENV_FILE = ".env"\n',
    ".env": f"# Synthetic data; never issued by a provider.\nDEMO_API_KEY={DEMO_VALUE}\n",
}


def create_workspace(output: Path, prefix: str = "step1-") -> Path:
    """Create a fresh directory so repeated runs preserve earlier files."""
    output.mkdir(parents=True, exist_ok=True)
    workspace = Path(mkdtemp(prefix=prefix, dir=output))
    for name, content in DEMO_FILES.items():
        (workspace / name).write_text(content, encoding="utf-8")
    return workspace
