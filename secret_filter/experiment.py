"""Read synthetic files directly (step 1) or through a LangChain agent (step 3)."""

import argparse
import json
from pathlib import Path
from tempfile import mkdtemp

MAX_FILE_BYTES = 64 * 1024
DEMO_FILES = {
    "config.py": '# Synthetic demo configuration.\nENV_FILE = ".env"\n',
    ".env": "# Synthetic data; never issued by a provider.\nDEMO_API_KEY=synthetic_demo_value\n",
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--agent", action="store_true", help="Run the step-3 agent against the local mock."
    )
    parser.add_argument("--port", type=int, default=8099, help="Local mock port for --agent (default: 8099).")
    args = parser.parse_args()
    output = Path(__file__).resolve().parent.parent / "output"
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
