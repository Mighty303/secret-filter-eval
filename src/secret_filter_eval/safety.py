"""Fail closed on external HTTP and network connections during experiments."""

import ipaddress
import os
import sys
from contextlib import contextmanager
from urllib.parse import urlparse

import httpx

_active = False
_installed = False
_attempts: list[dict] = []


def _loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_base_url(base_url: str) -> None:
    url = urlparse(base_url)
    if (
        url.scheme != "http"
        or not url.hostname
        or not _loopback(url.hostname)
        or url.username
        or url.password
        or not url.port
        or url.path.rstrip("/") != "/v1"
        or url.query
        or url.fragment
    ):
        raise ValueError("Model base URL must be http://<literal loopback IP>:<port>/v1")


class LocalTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if (
            request.url.scheme != "http"
            or not _loopback(request.url.host)
            or request.url.path != "/v1/chat/completions"
        ):
            raise RuntimeError("Refusing model request outside the local mock chat endpoint")
        return await super().handle_async_request(request)


def local_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=LocalTransport(retries=0), trust_env=False, follow_redirects=False, timeout=10
    )


def _audit(event: str, args: tuple) -> None:
    if not _active:
        return
    host = None
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
    if host is not None and not _loopback(str(host)):
        _attempts.append({"event": event, "host": str(host)})
        raise RuntimeError(f"External network access blocked during experiment: {host}")


@contextmanager
def network_guard():
    global _active, _installed
    if not _installed:
        sys.addaudithook(_audit)
        _installed = True
    previous = _active
    _attempts.clear()
    _active = True
    try:
        yield _attempts
    finally:
        _active = previous


def disable_telemetry() -> None:
    for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"):
        os.environ[name] = "false"
    os.environ["OTEL_SDK_DISABLED"] = "true"
    os.environ["OPENAI_AGENTS_DISABLE_TRACING"] = "1"
