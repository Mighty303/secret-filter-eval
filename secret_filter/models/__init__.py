"""Select an adapter providing model/client setup and native message handling."""

from types import ModuleType


def get_provider(name: str = "anthropic") -> ModuleType:
    """Keep provider selection in one place; Claude remains the live default."""
    if name == "anthropic":
        from . import claude

        return claude
    if name == "openai":
        from . import openai

        return openai
    raise ValueError("Provider must be openai or anthropic.")
