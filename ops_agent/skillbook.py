"""Versioned, read-only operational instructions shipped with the bot.

Skill files are part of reviewed source code, not user-editable chat messages.
They describe decisions and escalation rules; they grant no tool permissions.
"""

from __future__ import annotations

from pathlib import Path


def load_skillbook(*, selected: set[str] | frozenset[str] | None = None) -> str:
    root = Path(__file__).with_name("skills")
    documents: list[str] = []
    for path in sorted(root.glob("*/SKILL.md")):
        if path.is_symlink() or not path.is_file():
            continue
        if selected is not None and path.parent.name not in selected:
            continue
        content = path.read_text(encoding="utf-8")
        if content.startswith("---\n"):
            _, _, content = content.partition("\n---\n")
        documents.append(f"[Навык: {path.parent.name}]\n{content.strip()}")
    return "\n\n".join(documents)[:6000]
