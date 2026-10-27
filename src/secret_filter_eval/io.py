"""Small append-only evidence helpers."""

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel


def append_jsonl(path: Path, record: BaseModel | dict) -> None:
    with path.open("a", encoding="utf-8") as handle:
        data = record.model_dump(mode="json") if isinstance(record, BaseModel) else record
        handle.write(json.dumps(data, ensure_ascii=True) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
