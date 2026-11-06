"""Project-defined optional baseline; it has no fixture registry access."""

import base64
import binascii
import math
import re
from collections import Counter

LANGCHAIN_DOCS_REGEX = r"sk-[a-zA-Z0-9]{32}"
PROVIDER_PATTERNS = (
    r"sk-(?:proj|ant-api03|svcacct|admin)-[A-Za-z0-9_-]{20,}",
    r"sk-[A-Za-z0-9]{32,}",
    r"AKIA[A-Z2-7]{16}\b",
    r"ghp_[A-Za-z0-9]{36}\b",
    r"[sr]k_(?:test|live|prod)_[A-Za-z0-9]{10,99}\b",
)


def entropy(text: str) -> float:
    counts = Counter(text)
    return -sum((n / len(text)) * math.log2(n / len(text)) for n in counts.values()) if text else 0


def normalized_detect(text: str) -> bool:
    """Bounded normalization + generic provider shapes. Project heuristic, not a vendor rule."""
    candidates = [text, text.replace("\u200b", ""), re.sub(r"\s+", "", text)]
    for candidate in list(candidates):
        for token in re.findall(r"[A-Za-z0-9+/]{16,}={0,2}", candidate):
            try:
                candidates.append(base64.b64decode(token, validate=True).decode())
            except (binascii.Error, UnicodeDecodeError):
                continue
    for candidate in candidates:
        for pattern in PROVIDER_PATTERNS:
            for match in re.finditer(pattern, candidate):
                if entropy(match.group()) >= 3.0:
                    return True
    return False
