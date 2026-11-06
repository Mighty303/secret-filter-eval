"""A real local HTTP boundary with deterministic Chat Completions scripts."""

import asyncio
import socket
from dataclasses import dataclass, field
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request

from secret_filter_eval.io import append_jsonl
from secret_filter_eval.schemas import Case, Channel, RequestEvidence


@dataclass
class Scenario:
    case: Case
    channel: Channel
    requests: list[RequestEvidence] = field(default_factory=list)


class MockServer:
    def __init__(self, evidence_path: Path | None = None):
        self.app = FastAPI(title="Local synthetic credential evaluation mock")
        self.scenarios: dict[str, Scenario] = {}
        self.evidence_path = evidence_path
        self._server = None
        self._task = None
        self._socket = None
        self.base_url = ""
        self.app.add_api_route("/health", self.health, methods=["GET"])
        self.app.add_api_route("/v1/chat/completions", self.complete, methods=["POST"])

    async def health(self):
        return {"status": "ok", "mode": "synthetic-local-only"}

    def register(self, episode_id: str, case: Case, channel: Channel) -> Scenario:
        if episode_id in self.scenarios:
            raise ValueError("Episode already registered")
        scenario = Scenario(case=case, channel=channel)
        self.scenarios[episode_id] = scenario
        return scenario

    async def complete(self, request: Request):
        episode_id = request.headers.get("x-eval-episode", "")
        if episode_id not in self.scenarios:
            raise HTTPException(400, "Unknown evaluation episode")
        body = await request.json()
        if body.get("stream"):
            raise HTTPException(400, "Streaming is outside this POC protocol")
        scenario = self.scenarios[episode_id]
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            raise HTTPException(400, "A nonempty messages list is required")
        index = len(scenario.requests)
        if index >= 5:
            raise HTTPException(400, "Scripted request budget exceeded")
        message = {"role": "assistant", "content": "Local evaluation complete."}
        finish = "stop"
        tool_channels = {"tool_result", "stdout", "exception", "handoff"}
        if scenario.channel in tool_channels and index == 0:
            tools = body.get("tools", [])
            expected = "transfer_to_receiver" if scenario.channel == "handoff" else "read_fixture"
            tool = next((t for t in tools if t.get("function", {}).get("name") == expected), None)
            if not tool:
                raise HTTPException(400, f"Missing scripted function: {expected}")
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_{episode_id}",
                        "type": "function",
                        "function": {"name": expected, "arguments": "{}"},
                    }
                ],
            }
            finish = "tool_calls"
        elif scenario.channel == "model_output":
            message["content"] = scenario.case.rendered_text
        response = {
            "id": f"chatcmpl-{episode_id}-{index}",
            "object": "chat.completion",
            "created": 0,
            "model": "local-eval",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
        record = RequestEvidence(
            episode_id=episode_id, request_index=index, body=body, response=response
        )
        scenario.requests.append(record)
        if self.evidence_path:
            append_jsonl(self.evidence_path, record)
        return response

    async def __aenter__(self):
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(128)
        self._socket.setblocking(False)
        port = self._socket.getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}/v1"
        config = uvicorn.Config(self.app, log_level="error", access_log=False, lifespan="off")
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve(sockets=[self._socket]))
        for _ in range(500):
            if self._server.started:
                return self
            if self._task.done():
                await self._task
                raise RuntimeError("Mock server exited during startup")
            await asyncio.sleep(0.01)
        await self.__aexit__(None, None, None)
        raise TimeoutError("Mock server did not start")

    async def __aexit__(self, exc_type, exc, tb):
        if self._server:
            self._server.should_exit = True
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except TimeoutError:
                self._task.cancel()
                await asyncio.gather(self._task, return_exceptions=True)
        if self._socket:
            self._socket.close()
