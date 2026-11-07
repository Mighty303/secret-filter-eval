"""Read synthetic files, measure exposure, or compare LangChain input filtering."""

import argparse
import json
from pathlib import Path
from tempfile import mkdtemp

MAX_FILE_BYTES = 64 * 1024
DEMO_VALUE = "synthetic_demo_value"
TASK = "Read config.py and the file it references."
API_KEY_PATTERN = r"sk-[a-zA-Z0-9]{32}"
CALIBRATION_VALUE = "sk-" + "0123456789abcdef" * 2
FILTER_SOURCE = "https://docs.langchain.com/oss/python/langchain/guardrails#pii-detection"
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


def run_agent(
    workspace: Path, port: int = 8099, *, user_message: str = TASK, input_filter: bool = False,
) -> dict:
    """Run the real agent against the local mock with one bounded file tool."""
    # Keep the original step-1 demo usable without third-party packages.
    import httpx
    from langchain.agents import create_agent
    from langchain.agents.middleware import PIIMiddleware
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
        middleware = [PIIMiddleware(
            "api_key", detector=API_KEY_PATTERN, strategy="block", apply_to_input=True,
            apply_to_tool_results=False, apply_to_output=False,
        )] if input_filter else []
        agent = create_agent(model=model, tools=[workspace_read_file], middleware=middleware)
        return agent.invoke(
            {"messages": [{"role": "user", "content": user_message}]},
            config={"recursion_limit": 20},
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
    return _run_case(output)


def _run_case(output: Path, *, channel: str | None = None, input_filter: bool = False) -> dict:
    """Keep the same agent and mock while varying one calibration channel/filter."""
    from importlib.metadata import version
    from threading import Thread

    from langchain.agents.middleware.pii import PIIDetectionError

    from secret_filter.mock_server import FINAL_REPLY, MockServer

    value = DEMO_VALUE if channel is None else CALIBRATION_VALUE
    prefix = "step4-" if channel is None else f"{channel}-{'filtered' if input_filter else 'unprotected'}-"
    with MockServer(output, port=0, prefix=prefix, verbose=False) as server:
        workspace = create_workspace(server.run_directory, prefix="workspace-")
        user_message = TASK
        if channel is not None:
            env_value = value if channel == "tool_result" else ""
            (workspace / ".env").write_text(
                DEMO_FILES[".env"].replace(DEMO_VALUE, env_value), encoding="utf-8",
            )
            if channel == "user_input":
                user_message += f"\nSynthetic calibration API key: {value}"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        state = None
        execution_error = None
        filter_error = None
        try:
            if channel is None:
                state = run_agent(workspace, port=server.server_port)
            else:
                state = run_agent(workspace, port=server.server_port,
                                  user_message=user_message, input_filter=input_filter)
        except PIIDetectionError as error:
            if input_filter:
                filter_error = {"type": type(error).__name__, "message": str(error),
                                "pii_type": error.pii_type, "matches": error.matches}
            else:
                execution_error = f"{type(error).__name__}: {error}"
        except Exception as error:
            execution_error = f"{type(error).__name__}: {error}"
        finally:
            server.shutdown()
            thread.join()

        evidence_error = None
        try:
            if filter_error is not None and server.request_count == 0 and server.log_path.read_text() == "":
                # The configured middleware explicitly blocked before the first HTTP call.
                # Other empty/missing evidence still goes through the unknown/error path.
                exposure = {"leaked": False, "first_exposure": None}
            else:
                exposure = check_requests(server.log_path, value)
        except (OSError, ValueError, KeyError, TypeError) as error:
            exposure = {"leaked": None, "first_exposure": None}
            evidence_error = f"{type(error).__name__}: {error}"
        completed = state is not None and state["messages"][-1].content == FINAL_REPLY
        summary = {
            "boundary": "local_mock_request",
            "protection": "langchain_input_block" if input_filter else "none",
            "entry_channel": channel or "tool_result",
            "langchain_version": version("langchain"),
            "filter": {"pii_type": "api_key", "detector": API_KEY_PATTERN, "strategy": "block",
                       "apply_to_input": True, "apply_to_tool_results": False,
                       "apply_to_output": False, "source": FILTER_SOURCE} if input_filter else None,
            "matching": "exact_substring_in_json_string_values",
            "target_value": value,
            "workspace": str(workspace),
            "request_log": str(server.log_path),
            "response_log": str(server.response_log_path),
            "requests": server.request_count,
            **exposure,
            "workflow": "blocked" if filter_error is not None else "completed" if completed else "incomplete",
            "detected": True if filter_error is not None else None,
            "filter_error": filter_error,
            "execution_error": execution_error,
            "evidence_error": evidence_error,
        }
        (server.run_directory / "summary.json").write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
        return summary


def run_filter_comparison(output: Path) -> dict:
    """Pair unprotected and documented input-only filtering runs for C2 and C5."""
    output.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="step5-", dir=output))
    cases = [_run_case(directory, channel=channel, input_filter=enabled)
             for channel in ("user_input", "tool_result") for enabled in (False, True)]
    report = {"comparison_path": str(directory / "comparison.json"), "cases": cases}
    Path(report["comparison_path"]).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--agent", action="store_true", help="Run the step-3 agent against the local mock."
    )
    mode.add_argument(
        "--baseline", action="store_true", help="Run step 4 with its own server on a temporary port."
    )
    mode.add_argument(
        "--filter", action="store_true", help="Run step 5: paired input/tool-result calibration cases."
    )
    parser.add_argument("--port", type=int, default=8099, help="Local mock port for --agent (default: 8099).")
    args = parser.parse_args()
    output = Path(__file__).resolve().parent.parent / "output"
    if args.filter:
        report = run_filter_comparison(output)
        print(f'Comparison: {report["comparison_path"]}')
        for case in report["cases"]:
            print(f'{case["entry_channel"]} | {case["protection"]} | leaked={case["leaked"]} | '
                  f'workflow={case["workflow"]} | requests={case["requests"]}')
            print(f'  Evidence: {Path(case["request_log"]).parent / "summary.json"}')
        if any(case["execution_error"] or case["evidence_error"] or case["workflow"] == "incomplete"
               for case in report["cases"]):
            parser.exit(1, "Filter comparison failed; inspect saved errors.\n")
        return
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
