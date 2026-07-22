"""Shared "key=value,key=value" parsing for inline GUI param/override fields
(Subprocess Library appendix params, Recipe Builder timing overrides)."""

from __future__ import annotations


def coerce(v):
    for cast in (int, float):
        try:
            return cast(v)
        except ValueError:
            pass
    return v


def parse_kv(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        return {}
    result = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"Invalid entry {part!r}, expected key=value")
        k, v = part.split("=", 1)
        result[k.strip()] = coerce(v.strip())
    return result
