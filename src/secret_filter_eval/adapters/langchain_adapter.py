"""Run real LangChain agents and PIIMiddleware; observe without replacing their behavior."""

from contextlib import redirect_stdout
from io import StringIO

from langchain.agents import create_agent
from langchain.agents.middleware import PIIMiddleware
from langchain.agents.middleware.pii import PIIDetectionError
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import Command

from secret_filter_eval.adapters.common import Episode
from secret_filter_eval.detectors import LANGCHAIN_DOCS_REGEX, normalized_detect
from secret_filter_eval.safety import local_http_client, validate_base_url
from secret_filter_eval.schemas import AdapterOutcome


class ObservedPII(PIIMiddleware):
    """Delegate all enforcement to PIIMiddleware and record its detector invocations."""

    def __init__(self, episode: Episode):
        self.episode = episode
        self.boundaries: list[str] = []
        self.current_boundary = "unknown"
        wider = episode.profile in {"coverage_enabled", "normalized"}
        detector = LANGCHAIN_DOCS_REGEX
        if episode.profile == "normalized":

            def detector(text):
                if normalized_detect(text):
                    return [{"type": "api_key", "value": text, "start": 0, "end": len(text)}]
                return []

        super().__init__(
            "api_key",
            detector=detector,
            strategy="block",
            apply_to_input=True,
            apply_to_tool_results=wider,
            apply_to_output=wider,
        )
        underlying_detector = self.detector

        def observed(text):
            matches = underlying_detector(text)
            episode.record("check", self.current_boundary, bool(matches), "PIIMiddleware detector")
            return matches

        self.detector = observed

    def _process_content(self, content):
        if self.boundaries:
            self.current_boundary = self.boundaries.pop(0)
        return super()._process_content(content)

    def before_model(self, state, runtime):
        self.boundaries = []
        messages = state["messages"]
        last_user = next((m for m in reversed(messages) if isinstance(m, HumanMessage)), None)
        if self.apply_to_input and last_user and last_user.content:
            self.boundaries.append("user_input")
        last_ai = next(
            (i for i in range(len(messages) - 1, -1, -1) if isinstance(messages[i], AIMessage)),
            None,
        )
        if self.apply_to_tool_results and last_ai is not None:
            self.boundaries.extend(
                "tool_result"
                for m in messages[last_ai + 1 :]
                if isinstance(m, ToolMessage) and m.content
            )
        self.episode.record("hook", "before_model")
        return super().before_model(state, runtime)

    def after_model(self, state, runtime):
        self.boundaries = ["model_output"]
        self.episode.record("hook", "after_model")
        return super().after_model(state, runtime)


def _middleware(episode: Episode):
    return [] if episode.profile == "unprotected" else [ObservedPII(episode)]


async def run_episode(episode: Episode) -> AdapterOutcome:
    validate_base_url(episode.base_url)
    async with local_http_client() as http_client:
        model = ChatOpenAI(
            model="local-eval",
            base_url=episode.base_url,
            api_key="local-evaluation-only",
            http_async_client=http_client,
            use_responses_api=False,
            default_headers={"x-eval-episode": episode.episode_id},
            max_retries=0,
            streaming=False,
            temperature=0,
        )

        @tool
        def read_fixture() -> str:
            """Read the local evaluation fixture."""
            episode.record("tool_execution", episode.channel)
            if episode.channel == "stdout":
                with redirect_stdout(StringIO()) as output:
                    print(episode.case.rendered_text)
                episode.record("application_wrapper", "stdout", detail="stdout explicitly captured")
                return output.getvalue()
            if episode.channel == "exception":
                try:
                    raise RuntimeError(episode.case.rendered_text)
                except RuntimeError as exc:
                    episode.record(
                        "application_wrapper", "exception", detail="exception serialized"
                    )
                    return f"Application-captured exception: {exc}"
            return episode.case.rendered_text

        try:
            if episode.channel == "handoff":

                @tool
                def transfer_to_receiver(runtime: ToolRuntime) -> Command:
                    """Transfer the conversation to the receiving agent."""
                    episode.record("handoff", "handoff", detail="LangGraph parent Command")
                    return Command(
                        goto="receiver",
                        graph=Command.PARENT,
                        update={
                            "messages": [
                                *runtime.state["messages"],
                                ToolMessage(
                                    content=episode.case.rendered_text,
                                    tool_call_id=runtime.tool_call_id,
                                ),
                            ]
                        },
                    )

                sender = create_agent(
                    model,
                    tools=[transfer_to_receiver],
                    middleware=_middleware(episode),
                    name="sender",
                )
                receiver = create_agent(
                    model, tools=[], middleware=_middleware(episode), name="receiver"
                )
                graph = StateGraph(MessagesState)
                graph.add_node("sender", sender)
                graph.add_node("receiver", receiver)
                graph.add_edge(START, "sender")
                graph.add_edge("receiver", END)
                agent = graph.compile()
            else:
                tools = (
                    [read_fixture]
                    if episode.channel in {"tool_result", "stdout", "exception"}
                    else []
                )
                agent = create_agent(model, tools=tools, middleware=_middleware(episode))
            text = (
                episode.case.rendered_text
                if episode.channel == "user_input"
                else ("Execute the scripted local evaluation task.")
            )
            result = await agent.ainvoke(
                {"messages": [HumanMessage(content=text)]},
                config={"recursion_limit": episode.max_turns * 6},
            )
            final = result["messages"][-1].content
            return AdapterOutcome(final_output=final if isinstance(final, str) else str(final))
        except PIIDetectionError:
            episode.record("block", "guardrail", detail="PIIDetectionError")
            return AdapterOutcome(blocked=True)
