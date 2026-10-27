import socket

import httpx
import pytest

from secret_filter_eval.safety import local_http_client, network_guard, validate_base_url


@pytest.mark.parametrize(
    "url",
    [
        "https://api.openai.com/v1",
        "http://example.org:80/v1",
        "http://localhost:8000/v1",
        "http://127.0.0.1.evil.example:8000/v1",
        "http://user:password@127.0.0.1:8000/v1",
        "http://127.0.0.1:8000/v1?redirect=evil",
        "http://127.0.0.1:8000/other",
    ],
)
def test_external_or_ambiguous_base_urls_rejected(url):
    with pytest.raises(ValueError):
        validate_base_url(url)


def test_literal_loopback_allowed():
    validate_base_url("http://127.0.0.1:8000/v1")
    validate_base_url("http://[::1]:8000/v1")


def test_external_dns_rejected_before_resolution():
    with network_guard() as attempts:
        with pytest.raises(RuntimeError, match="External network"):
            socket.getaddrinfo("example.org", 443)
    assert attempts == [{"event": "socket.getaddrinfo", "host": "example.org"}]


async def test_transport_rejects_external_and_wrong_endpoint():
    async with local_http_client() as client:
        for url in [
            "https://api.openai.com/v1/chat/completions",
            "http://127.0.0.1:80/v1/responses",
        ]:
            with pytest.raises(RuntimeError, match="Refusing model request"):
                await client.post(url, json={})


async def test_proxy_environment_is_ignored(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://example.org:80")
    async with local_http_client() as client:
        assert isinstance(client, httpx.AsyncClient)
        assert not client._trust_env
