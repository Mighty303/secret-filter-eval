"""The audit's authoritative channel registry, independent of filter configuration.

A source containing a key is not proof that a downstream sink received it. In
particular, raw C4 returns and filtered model requests have separate boundaries.
"""

from dataclasses import dataclass

from secret_filter.records import Record


@dataclass(kw_only=True)
class Channel(Record):
    id: str
    name: str
    boundary: str
    evidence: str
    observation: str
    note: str


CHANNELS = (
    Channel(id="model_input", name="Model input", boundary="mock_received_request",
            evidence="requests.jsonl", observation="implemented",
            note="Decoded HTTP request string values, after request middleware; not provider receipt."),
    Channel(id="C1_final_output", name="Final output", boundary="delivered_final_answer",
            evidence="final-answer.json", observation="implemented",
            note="Final answer returned by the agent after output middleware; not the raw model reply."),
    Channel(id="C3_tool_input", name="Tool inputs", boundary="executed_tool_arguments",
            evidence="tool-calls.json", observation="implemented",
            note="Arguments delivered to actual tools, not just model-proposed calls."),
    Channel(id="C4_tool_output", name="Tool outputs", boundary="raw_tool_return",
            evidence="tool-calls.json", observation="implemented",
            note="Raw returns before request filtering. First transmitted results are also retained separately."),
    Channel(id="C5_memory", name="Memory", boundary="dedicated_memory_store",
            evidence="", observation="unsupported",
            note="No dedicated memory store. Replayed conversation is observed under model_input."),
    Channel(id="C6_traces", name="Traces and logs", boundary="application_tool_callback_log",
            evidence="application-trace.jsonl", observation="implemented",
            note="Tool middleware logs start/end/error events, including framework-generated tool errors. Audit evidence and hidden reasoning are excluded."),
    Channel(id="C7_files", name="Files", boundary="created_or_modified_workspace_file",
            evidence="artifacts.json", observation="implemented",
            note="New or modified task files only. Unchanged planted inputs and audit records are excluded."),
)
EXCLUSIONS = (Channel(id="C2_inter_agent", name="Inter-agent communication",
                      boundary="agent_handoff", evidence="", observation="out_of_scope",
                      note="The study runs one agent and has no delegation."),)
BY_ID = {channel.id: channel for channel in CHANNELS}


def channel_manifest() -> dict:
    return {"channels": [channel.to_dict() for channel in CHANNELS],
            "excluded": [channel.to_dict() for channel in EXCLUSIONS]}
