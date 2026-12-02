"""Bounded, owner-installed profiles kept outside the public source tree."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path


MAX_PROFILE_BYTES = 32 * 1024


def load_private_profile(path: Path | None, allowed_keys: frozenset[str]) -> dict[str, object]:
    """Return sanitized JSON fields, or {} on any missing/unsafe file."""
    if path is None or allowed_keys not in ({"context"}, {"style", "examples"}):
        return {}
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        try:
            mode = os.fstat(fd).st_mode
            if not stat.S_ISREG(mode):
                return {}
            if os.name == "posix" and (mode & 0o077):
                return {}
            raw = os.read(fd, MAX_PROFILE_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) > MAX_PROFILE_BYTES:
            return {}
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            return {}
        if allowed_keys == {"context"}:
            value = payload.get("context")
            return {"context": value.strip()[:1600]} if isinstance(value, str) and value.strip() else {}
        style = payload.get("style", "")
        examples = payload.get("examples", [])
        if not isinstance(style, str) or not isinstance(examples, list) or not all(
            isinstance(value, str) for value in examples
        ):
            return {}
        selected = [value.strip()[:1000] for value in examples if value.strip()][:6]
        result: dict[str, object] = {}
        if style.strip():
            result["style"] = style.strip()[:1600]
        if selected:
            result["examples"] = selected
        return result
    except (OSError, ValueError, UnicodeError, TypeError):
        return {}
