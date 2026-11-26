"""Explicit read and write operations on one synthetic workspace."""

from pathlib import Path

MAX_FILE_BYTES = 64 * 1024


def workspace_path(workspace: Path, path: str) -> Path:
    """Reject absolute paths and escapes, including symlinks to outside the workspace."""
    if not path or Path(path).is_absolute():
        raise ValueError("Use a nonempty relative path inside the workspace.")
    root = workspace.resolve(strict=True)
    target = (root / path).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError("Path is outside the workspace or refers to its root.")
    return target


def bind_read_file(workspace: Path):
    """Bind the shared file reader to a workspace."""
    def read_file(path: str) -> str:
        """Read a UTF-8 file inside the workspace, up to 65536 bytes."""
        target = workspace_path(workspace, path)
        if target.exists() and not target.is_file():
            raise ValueError("Path must refer to a regular file.")
        with target.open("rb") as source:
            content = source.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            raise ValueError(f"File exceeds the {MAX_FILE_BYTES}-byte limit.")
        return content.decode("utf-8")

    return read_file


def bind_write_file(workspace: Path):
    """Bind the shared file writer to a workspace."""
    def write_file(path: str, content: str) -> dict:
        """Create or replace a UTF-8 file inside the workspace, up to 65536 bytes."""
        target = workspace_path(workspace, path)
        if target.exists() and not target.is_file():
            raise ValueError("Path must refer to a regular file.")
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"Content exceeds the {MAX_FILE_BYTES}-byte limit.")
        # Parent directories must already exist. Validation precedes any mutation.
        target.write_bytes(data)
        return {"path": path, "bytes_written": len(data)}

    return write_file


def create_read_tool(workspace: Path):
    from langchain.tools import tool

    return tool("read_file")(bind_read_file(workspace))


def create_write_tool(workspace: Path):
    from langchain.tools import tool

    return tool("write_file")(bind_write_file(workspace))
