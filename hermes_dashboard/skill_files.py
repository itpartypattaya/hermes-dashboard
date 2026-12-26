"""The skills in the folder skills/ of the agent, found the way Hermes finds them (agent/skill_utils.py, v1.1.1).

A skill is a folder with SKILL.md, at any depth; its name is the one in the front matter, else that of the folder.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .common import home, read_text_safe

# agent/skill_utils.py: EXCLUDED_SKILL_DIRS, SKILL_SUPPORT_DIRS, ESSENTIAL_SKILLS
NOT_SKILLS = frozenset((
    ".git", ".github", ".hub", ".archive", ".curator_backups", ".locks", ".hermes-dist", ".venv", "venv", "node_modules",
    "site-packages", "__pycache__", ".tox", ".nox", ".pytest_cache", ".mypy_cache", ".ruff_cache"))
SUPPORT = frozenset(("references", "templates", "assets", "scripts"))
ESSENTIAL = "hermes-agent"  # Hermes does not let anybody switch it off


def yaml_list(text: str, key: str) -> list[str]:
    """`key: [a, b]`, `key: a` or a block of `- a` lines; the system python has no PyYAML."""
    m = re.search(rf"^[ \t]*{key}:[ \t]*(.*)((?:\n[ \t]*(?:-[ \t].*|#.*)?(?=\n|\Z))*)", text, re.M)
    if not m:
        return []
    items = m[1].split(" #")[0].strip().strip("\"'[]").split(",")
    items += [line.strip()[1:].split(" #")[0] for line in m[2].splitlines() if line.strip().startswith("-")]
    return [v for v in (i.strip().strip("\"'") for i in items) if v not in ("", "null", "~")]


def about(head: str) -> str:
    """The `description:` of a front matter or of a plugin.yaml, in one line."""
    m = re.search(r"^description:[ \t]*(.*(?:\n[ \t]+.*)*)", head, re.M)
    return re.sub(r"^[|>][+-]?\s*", "", " ".join(m[1].split())).strip("\"'") if m else ""


def found(root: Path | None = None) -> list[dict]:
    """[{"name", "path", "rel", "head"}], "head" is the front matter."""
    root, out, seen = root or home() / "skills", [], set()
    for folder, dirs, files in os.walk(root, followlinks=True):
        real = os.path.realpath(folder)
        if real in seen:            # a link back up the tree, or a second view of the same skill
            dirs[:] = []
            continue
        seen.add(real)
        is_skill = "SKILL.md" in files
        dirs[:] = sorted(d for d in dirs if d not in NOT_SKILLS and not (is_skill and d in SUPPORT))
        if not is_skill:
            continue
        path = Path(folder)
        text = read_text_safe(path / "SKILL.md").lstrip("\ufeff")
        end = re.search(r"\n---[ \t]*(?:\n|\Z)", text[3:]) if text.startswith("---") else None
        head = text[3:end.start() + 3] if end else ""
        name = re.search(r"^name:[ \t]*(.+)$", head, re.M)
        name = (name[1].split(" #")[0].strip().strip("\"'") if name else "") or path.name
        out.append({"name": name, "path": path, "rel": path.relative_to(root).as_posix(), "head": head})
    return out
