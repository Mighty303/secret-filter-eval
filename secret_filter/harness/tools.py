"""Workspace-bounded tools that the agent can execute locally."""

from pathlib import Path

from secret_filter.records import FileRead

MAX_FILE_BYTES = 64 * 1024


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


def create_file_tool(workspace: Path, *, reads: list[FileRead] | None = None):
    """Bind the file tool to one workspace before giving it to the agent."""
    # Plain file reads remain usable without installing LangChain.
    from langchain.tools import tool

    @tool("read_file")
    def workspace_read_file(path: str) -> str:
        """Read a UTF-8 file using a relative path inside the demo workspace."""
        try:
            content = read_file(path, workspace)
        except Exception as error:
            if reads is not None:
                reads.append(FileRead(path=path, error=type(error).__name__))
            raise
        if reads is not None:
            reads.append(FileRead(path=path, content=content))
        return content

    return workspace_read_file
