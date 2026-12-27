"""Turns the domain's frozen dataclasses into JSON-ready values and back, for
storage adapters. Decoding is driven by the dataclasses' type hints, so a new
field needs no change here as long as its type is one handled below.

Handled: str, int, bool, Decimal, date, datetime, Enums, X | None, tuple[X, ...],
fixed tuples, frozenset[X], Mapping[K, V], nested dataclasses and BriefHistory.
"""

import dataclasses
import types
import typing
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import Enum

from travel_scout.brief import Brief, BriefHistory, EndReason


def encode(value):
    """A JSON-ready value: dicts, lists, strings, numbers, booleans and None."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, BriefHistory):
        return {
            "versions": [encode(v) for v in value.versions],
            "approved_version": value.approved_version,
            "ended_because": encode(value.ended_because),
        }
    if dataclasses.is_dataclass(value):
        return {
            f.name: encode(getattr(value, f.name)) for f in dataclasses.fields(value)
        }
    if isinstance(value, Mapping):
        # Keys may be Enums or tuples, so a mapping is a list of pairs.
        return [[encode(k), encode(v)] for k, v in value.items()]
    if isinstance(value, frozenset):
        # Sorted so the same set always encodes the same way.
        return sorted((encode(item) for item in value), key=repr)
    if isinstance(value, (tuple, list)):
        return [encode(item) for item in value]
    raise TypeError(f"Can't encode {type(value).__name__}")


def decode(kind, data):
    """The value of type `kind` that `encode` turned into `data`."""
    if kind is BriefHistory:
        return BriefHistory.restore(
            versions=tuple(decode(Brief, v) for v in data["versions"]),
            approved_version=data["approved_version"],
            ended_because=decode(EndReason | None, data["ended_because"]),
        )
    origin = typing.get_origin(kind)
    args = typing.get_args(kind)
    if origin in (typing.Union, types.UnionType):
        if data is None and type(None) in args:
            return None
        (inner,) = [a for a in args if a is not type(None)]
        return decode(inner, data)
    if dataclasses.is_dataclass(kind):
        hints = typing.get_type_hints(kind)
        return kind(
            **{
                f.name: decode(hints[f.name], data[f.name])
                for f in dataclasses.fields(kind)
                if f.name in data
            }
        )
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(decode(args[0], item) for item in data)
        return tuple(decode(a, item) for a, item in zip(args, data, strict=True))
    if origin is list:
        return [decode(args[0], item) for item in data]
    if origin is frozenset:
        return frozenset(decode(args[0], item) for item in data)
    if origin in (Mapping, dict):
        key, val = args
        return {decode(key, k): decode(val, v) for k, v in data}
    if isinstance(kind, type):
        if issubclass(kind, Enum):
            return kind(data)
        if kind is Decimal:
            return Decimal(data)
        if kind is datetime:
            return datetime.fromisoformat(data)
        if kind is date:
            return date.fromisoformat(data)
        if kind in (str, int, bool):
            return data
    raise TypeError(f"Can't decode {kind!r}")
