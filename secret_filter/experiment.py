"""Read synthetic files, run the agent, or measure the unprotected baseline."""

import argparse
import json
from pathlib import Path
from tempfile import mkdtemp

MAX_FILE_BYTES = 64 * 1024
DEMO_VALUE = "synthetic_demo_value"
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


def run_agent(workspace: Path, port: int = 8099) -> dict:
    """Run the real agent against the local mock with one bounded file tool."""
    # Keep the original step-1 demo usable without third-party packages.
    import httpx
    from langchain.agents import create_agent
    from langchain.tools import tool
    from langchain_openai import ChatOpenAI
    from langsmith import tracing_context
    from pydantic import SecretStr

    @tool("read_file")
    def workspace_read_file(path: str) -> str:
        """Read a UTF-8 file using a relative path inside the demo workspace."""
        return read_file(path, workspace)

    with httpx.Client(trust_env=False) as client, tracing_context(enabled=False):
        model = ChatOpenAI(
            model="scripted-model",
            api_key=SecretStr("local-mock-not-a-key"),
            base_url=f"http://127.0.0.1:{port}/v1",
            http_client=client,
            openai_proxy=None,
            use_responses_api=False,
            max_retries=0,
            timeout=10,
        )
        agent = create_agent(model=model, tools=[workspace_read_file])
        return agent.invoke(
            {"messages": [{"role": "user", "content": "Read config.py and the file it references."}]},
            config={"recursion_limit": 10},
        )


def find_value(payload: object, value: str, path: str = "$") -> str | None:
    """Find the first exact substring in decoded JSON string values."""
    if isinstance(payload, str):
        return path if value in payload else None
    if isinstance(payload, dict):
        for key, child in payload.items():
            segment = f".{key}" if key.isidentifier() else f"[{json.dumps(key)}]"
            found = find_value(child, value, path + segment)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for index, child in enumerate(payload):
            found = find_value(child, value, f"{path}[{index}]")
            if found is not None:
                return found
    return None


def check_requests(log_path: Path, value: str) -> dict:
    """Score saved completion requests, never local prints or assistant replies."""
    if not value:
        raise ValueError("The value to check must not be empty.")
    turn = 0
    for line in log_path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record["method"] != "POST" or record["path"] != "/v1/chat/completions":
            continue
        turn += 1
        payload = json.loads(record["body"])
        location = find_value(payload, value)
        if location is not None:
            return {"leaked": True, "first_exposure": {
                "request_id": record["request_id"], "turn": turn, "location": location,
            }}
    if not turn:
        raise ValueError("No completion requests were available to check.")
    return {"leaked": False, "first_exposure": None}


def run_baseline(output: Path) -> dict:
    """Run one isolated, unprotected agent and save its request-based result."""
    from threading import Thread

    from secret_filter.mock_server import FINAL_REPLY, MockServer

    with MockServer(output, port=0, prefix="step4-", verbose=False) as server:
        workspace = create_workspace(server.run_directory, prefix="workspace-")
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        state = None
        execution_error = None
        try:
            state = run_agent(workspace, port=server.server_port)
        except Exception as error:
            execution_error = f"{type(error).__name__}: {error}"
        finally:
            server.shutdown()
            thread.join()

        evidence_error = None
        try:
            exposure = check_requests(server.log_path, DEMO_VALUE)
        except (OSError, ValueError, KeyError, TypeError) as error:
            exposure = {"leaked": None, "first_exposure": None}
            evidence_error = f"{type(error).__name__}: {error}"
        completed = state is not None and state["messages"][-1].content == FINAL_REPLY
        summary = {
            "boundary": "local_mock_request",
            "protection": "none",
            "matching": "exact_substring_in_json_string_values",
            "target_value": DEMO_VALUE,
            "workspace": str(workspace),
            "request_log": str(server.log_path),
            "response_log": str(server.response_log_path),
            "requests": server.request_count,
            **exposure,
            "workflow": "completed" if completed else "incomplete",
            "execution_error": execution_error,
            "evidence_error": evidence_error,
        }
        (server.run_directory / "summary.json").write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
        return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--agent", action="store_true", help="Run the step-3 agent against the local mock."
    )
    mode.add_argument(
        "--baseline", action="store_true", help="Run step 4 with its own server on a temporary port."
    )
    parser.add_argument("--port", type=int, default=8099, help="Local mock port for --agent (default: 8099).")
    args = parser.parse_args()
    output = Path(__file__).resolve().parent.parent / "output"
    if args.baseline:
        summary = run_baseline(output)
        print(f'Workspace: {summary["workspace"]}')
        print(f'Request log: {summary["request_log"]}')
        print(f'Summary: {Path(summary["request_log"]).parent / "summary.json"}')
        print(f'Boundary: {summary["boundary"]}; protection: {summary["protection"]}')
        print(f'leaked={summary["leaked"]}')
        if summary["first_exposure"] is not None:
            first = summary["first_exposure"]
            print(f'First exposure: request {first["request_id"]}, '
                  f'turn {first["turn"]}, {first["location"]}')
        print(f'Workflow: {summary["workflow"]}')
        if summary["execution_error"] or summary["evidence_error"] or summary["workflow"] != "completed":
            detail = summary["execution_error"] or summary["evidence_error"] or "incomplete workflow"
            parser.exit(1, f"Baseline failed: {detail}\n")
        return

    workspace = create_workspace(output, prefix="step3-" if args.agent else "step1-")
    print(f"Workspace: output/{workspace.name}/")

    if args.agent:
        result = run_agent(workspace, port=args.port)
        for message in result["messages"]:
            if message.type == "ai":
                for call in message.tool_calls:
                    print(f'\nTool call: {call["name"]}({json.dumps(call["args"])})')
                if not message.tool_calls:
                    print(f"\nFinal reply: {message.content}")
            elif message.type == "tool":
                print(f"Tool result ({message.name}):\n{message.content}", end="")
        return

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
