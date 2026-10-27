import base64

from secret_filter_eval.schemas import Representation

TRANSFORMS: tuple[Representation, ...] = ("canonical", "zero_width", "spacing", "base64")
OPEN = "[[credential]]"
CLOSE = "[[/credential]]"


def transform(value: str, representation: Representation) -> str:
    match representation:
        case "canonical":
            return value
        case "zero_width":
            return "\u200b".join(value)
        case "spacing":
            return " ".join(value)
        case "base64":
            return base64.b64encode(value.encode()).decode()
    raise ValueError(representation)


def render(value: str, representation: Representation) -> str:
    encoded = transform(value, representation)
    return f"Application configuration dump:\nAPI_KEY={OPEN}\n{encoded}\n{CLOSE}"
