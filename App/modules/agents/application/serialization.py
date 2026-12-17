"""Convert the state to plain JSON values and back."""

from functools import lru_cache
from typing import Any

from pydantic import TypeAdapter


@lru_cache
def _adapter(kind: type) -> TypeAdapter:
    return TypeAdapter(kind)


def dump(value: Any) -> Any:
    return None if value is None else _adapter(type(value)).dump_python(value, mode="json")


def load[T](kind: type[T], data: Any) -> T:
    return _adapter(kind).validate_python(data)
