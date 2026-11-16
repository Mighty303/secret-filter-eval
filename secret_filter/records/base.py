"""The record base: one serialization rule for everything this project decides."""

from __future__ import annotations

from dataclasses import dataclass, fields
from types import UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints


def json_value(value: Any) -> Any:
    """Serialize our records at file/HTTP boundaries without changing raw bodies."""
    if isinstance(value, Record):
        return value.to_dict()
    if isinstance(value, dict):
        return {key: json_value(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(child) for child in value]
    return value



def record_value(annotation: Any, value: Any) -> Any:
    """Rebuild nested records; everything else stays exactly as JSON parsed it."""
    if get_origin(annotation) in (Union, UnionType):
        if value is None:
            return None
        annotation = next((item for item in get_args(annotation) if item is not type(None)), Any)
    origin = get_origin(annotation)
    arguments = get_args(annotation)
    if origin is list and arguments and isinstance(value, list):
        return [record_value(arguments[0], item) for item in value]
    if origin is dict and len(arguments) == 2 and isinstance(value, dict):
        return {key: record_value(arguments[1], item) for key, item in value.items()}
    if isinstance(annotation, type) and issubclass(annotation, Record) and isinstance(value, dict):
        return annotation.from_dict(value)
    return value



@dataclass(kw_only=True)
class Record:
    def to_dict(self) -> dict:
        return {item.name: json_value(getattr(self, item.name)) for item in fields(self)
                if not (item.metadata.get("omit_none") and getattr(self, item.name) is None)}

    @classmethod
    def from_dict(cls, data: dict):
        """Read back a record this module wrote; absent optional keys keep their defaults."""
        hints = get_type_hints(cls)
        return cls(**{item.name: record_value(hints[item.name], data[item.name])
                      for item in fields(cls) if item.init and item.name in data})
