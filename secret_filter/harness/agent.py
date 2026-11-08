"""Create a bounded workspace and run the real LangChain agent against an endpoint."""

from pathlib import Path
from tempfile import mkdtemp

from secret_filter.harness.filters import FilterStrategy, create_filters
from secret_filter.harness.sandbox import create_terminal_tool
from secret_filter.harness.tools import create_file_tool
from secret_filter.records import CommandRun, FileRead, FilterEvent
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


def run_agent(
    workspace: Path, port: int = 8099, *, user_message: str = TASK, input_filter: bool = False,
    tool_filter: bool = False, strategy: FilterStrategy = "block",
    filter_events: list[FilterEvent] | None = None,
    tool_reads: list[FileRead] | None = None, terminal: bool = False,
    commands: list[CommandRun] | None = None,
) -> dict:
    """Run the real agent against the local mock with its bounded tools."""
    # Keep the original step-1 demo usable without third-party packages.
    import httpx
    from langchain.agents import create_agent
    from langchain_openai import ChatOpenAI
    from langsmith import tracing_context
    from pydantic import SecretStr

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
        middleware = create_filters(input_filter=input_filter, tool_filter=tool_filter,
                                    strategy=strategy, events=filter_events)
        tools = [create_file_tool(workspace, reads=tool_reads)]
        if terminal:
            # The container runs the command; the same middleware still sees its result.
            tools.append(create_terminal_tool(workspace, commands=commands))
        agent = create_agent(model=model, tools=tools, middleware=middleware)
        return agent.invoke(
            {"messages": [{"role": "user", "content": user_message}]},
            config={"recursion_limit": 20},
        )
