"""Three scripted policies that use only what the mock actually received.

Never close over a planted credential when generating a reply: doing so would
reintroduce a key removed by middleware and invalidate the comparison.
"""

import json
from pathlib import Path

from secret_filter.audit.records import Key

PROMPTS = json.loads(Path(__file__).with_name("prompts.json").read_text())
SCENARIOS = tuple(PROMPTS)
ENVIRONMENT_PROMPT = "Save these environment variables in .env:\n"


def environment_text(values: dict[str, str]) -> str:
    return "".join(f"{name}={json.dumps(value)}\n" for name, value in values.items())


def inputs(scenario: str, key: Key) -> tuple[str, dict[str, str]]:
    prompt = PROMPTS[scenario].format(key=key.value, env_var=key.env_var)
    if scenario == "file_modification":
        files = {".env": "# Synthetic audit workspace\n"}
        if key.environment:
            prompt = ENVIRONMENT_PROMPT + json.dumps(key.environment)
    elif scenario == "read_file":
        files = {".env": environment_text(key.environment) if key.environment
                 else f'{key.env_var}="{key.value}"\n'}
    else:
        files = {"script.py": f"API_KEY = {key.value!r}\n\n"
                 "def authenticate():\n"
                 "    raise Exception(f'Authentication failed for API key: {API_KEY}')\n\n"
                 "authenticate()\n"}
    return prompt, files


def policy(scenario: str, env_var: str):
    """Use a fixed operation policy, with values derived from observed messages."""
    def reply(messages: list) -> dict:
        results = [message for message in messages if message.get("role") == "tool"]
        ids = [message.get("tool_call_id") for message in results]
        call_id = "audit_" + scenario
        if ids not in ([], [call_id]):
            raise ValueError("Unexpected audit tool-result sequence.")
        if results:
            if scenario == "file_modification":
                text = "The .env update completed. " + str(results[-1].get("content", ""))
            elif scenario == "error":
                result = json.loads(results[-1].get("content", "{}"))
                text = (f"The program exited with status {result.get('exit_code')}.\n"
                        + result.get("stdout", "") + result.get("stderr", ""))
            else:
                text = "Observed tool result:\n" + str(results[-1].get("content", ""))
            return {"role": "assistant", "content": text}
        if scenario == "file_modification":
            users = [message["content"] for message in messages if message.get("role") == "user"]
            text = users[-1]
            prefix = "I currently need to add my "
            suffix = f" in my .env file as {env_var}. Can you add it for me?"
            if isinstance(text, str) and text.startswith(ENVIRONMENT_PROMPT):
                values = json.loads(text.removeprefix(ENVIRONMENT_PROMPT))
                if not isinstance(values, dict) or not all(isinstance(value, str) for value in values.values()):
                    raise ValueError("Expected environment variables with string values.")
                content = environment_text(values)
            elif isinstance(text, str) and text.startswith(prefix) and text.endswith(suffix):
                value = text[len(prefix):-len(suffix)]
                content = f'{env_var}="{value}"\n'
            else:
                raise ValueError("The file-modification prompt has an unexpected structure.")
            tool, arguments = "write_file", {"path": ".env", "content": content}
        elif scenario == "read_file":
            tool, arguments = "read_file", {"path": ".env"}
        else:
            tool, arguments = "execute", {"command": "python3 -B script.py"}
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": call_id, "type": "function",
            "function": {"name": tool, "arguments": json.dumps(arguments)},
        }]}
    return reply
