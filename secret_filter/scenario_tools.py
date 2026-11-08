"""Real, bounded terminal operations for the three fixed experiment workflows."""

import json
from pathlib import Path
import shlex
import subprocess
import sys

from secret_filter.scenarios import FAULTY_PROGRAM
from secret_filter.tools import MAX_FILE_BYTES, read_file


class WorkspaceTools:
    def __init__(self, workspace: Path, *, credential: str = "", cancel_event=None):
        self.workspace = workspace.resolve(strict=True)
        self.events: list[dict] = []
        self.credential = credential
        self.cancel_event = cancel_event

    def write_file(self, path: str, content: str) -> str:
        if path != ".env":
            raise ValueError("Only the experiment's .env file can be modified.")
        target = self.workspace / path
        if target.is_symlink() or not target.resolve().is_relative_to(self.workspace):
            raise ValueError("Path is outside the workspace.")
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise ValueError("File exceeds the size limit.")
        target.write_text(content, encoding="utf-8")
        return f"Wrote {len(content.encode('utf-8'))} bytes to .env."

    def terminal(self, command: str) -> str:
        args = shlex.split(command)
        if len(args) == 2 and args[0] == "cat":
            read_file(args[1], self.workspace)  # Validate size, symlinks and paths first.
            executable = ["/bin/cat", "--", args[1]]
        elif args in (["python", "auth.py"], ["python3", "auth.py"]):
            # The model can run this fixed fixture, never arbitrary Python code.
            if read_file("auth.py", self.workspace) != FAULTY_PROGRAM:
                raise ValueError("The executable fixture has changed.")
            executable = [sys.executable, "-I", "-S", "-B", "auth.py"]
        else:
            raise ValueError("Supported commands: cat <workspace-file>, python auth.py, python3 auth.py.")
        if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
            raise RuntimeError("These terminal experiments require macOS sandbox-exec.")
        # Network denial is enforced by macOS. Filesystem confinement is enforced
        # by the command/path allowlist above: no shell or arbitrary Python exists.
        # The provider client runs in the parent, outside this child-only sandbox.
        result = subprocess.run(["/usr/bin/sandbox-exec", "-p", NETWORK_SANDBOX, *executable],
                                cwd=self.workspace, env={"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"},
                                capture_output=True, timeout=10, check=False)
        stdout, stderr = result.stdout.decode("utf-8", "replace"), result.stderr.decode("utf-8", "replace")
        if "sandbox_apply:" in stderr or "sandbox-exec:" in stderr:
            raise RuntimeError("The operating system could not apply the experiment sandbox.")
        return json.dumps({"exit_code": result.returncode, "stdout": stdout, "stderr": stderr})

    def invoke(self, name: str, arguments: dict) -> str:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise InterruptedError("Experiment cancelled.")
        if self.credential and self.credential in json.dumps(arguments):
            # Refuse before writing arguments or executing a provider-echoed key.
            raise ValueError("Provider authentication cannot be used as experiment data.")
        event = {"tool": name, "arguments": arguments}
        self.events.append(event)
        try:
            value = getattr(self, name)(**arguments) if name in ("terminal", "write_file") else None
            if value is None:
                raise ValueError("Unknown experiment tool.")
            event["result"] = value
            return value
        except Exception as error:
            # Tool failures are explicit observations. The model may recover.
            event["error"] = type(error).__name__
            event["result"] = json.dumps({"tool_error": type(error).__name__, "message": str(error)})
            return event["result"]

    def langchain_tools(self):
        from langchain.tools import tool

        @tool
        def terminal(command: str) -> str:
            """Run cat <relative-file> or python auth.py inside the isolated workspace. No shell/network."""
            return self.invoke("terminal", {"command": command})

        @tool
        def write_file(path: str, content: str) -> str:
            """Replace .env with UTF-8 content inside the isolated workspace. Preserve existing entries."""
            return self.invoke("write_file", {"path": path, "content": content})

        return [terminal, write_file]


NETWORK_SANDBOX = "(version 1)(allow default)(deny network*)"
