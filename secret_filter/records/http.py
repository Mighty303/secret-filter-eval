"""Captured request and response bodies, kept exactly as they were sent."""

from __future__ import annotations

from dataclasses import dataclass, field

from secret_filter.records.base import Record


@dataclass(kw_only=True)
class RequestRecord(Record):
    request_id: int
    method: str
    path: str
    body: str | None
    body_base64: str | None = field(default=None, metadata={"omit_none": True})



@dataclass(kw_only=True)
class ResponseRecord(Record):
    request_id: int
    status: int
    body: str
