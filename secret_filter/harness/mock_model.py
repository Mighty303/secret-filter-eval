"""The scripted local model: OpenAI's Chat Completions shape, served by our own mock.

This is the only model that costs nothing and replies identically every run, so every
repeatable experiment uses it. It speaks Chat Completions because mock_server.py serves
that shape -- not because OpenAI is involved. No credential and no network leave the
machine: the key is a placeholder and the base URL is loopback.
"""

MODEL = "scripted-model"
PLACEHOLDER_KEY = "local-mock-not-a-key"


def scripted_model(port: int, *, timeout: int = 10):
    """Point a chat model at the local mock on this port."""
    # Keep the file-only demos usable without third-party packages.
    import httpx
    from langchain_openai import ChatOpenAI
    from pydantic import SecretStr

    client = httpx.Client(trust_env=False)
    model = ChatOpenAI(
        model=MODEL,
        api_key=SecretStr(PLACEHOLDER_KEY),
        base_url=f"http://127.0.0.1:{port}/v1",
        http_client=client,
        openai_proxy=None,
        use_responses_api=False,
        max_retries=0,
        timeout=timeout,
    )
    return model, client
