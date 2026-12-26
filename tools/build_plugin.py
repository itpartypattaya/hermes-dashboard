"""Put together the tree of the Hermes plugin: the shell from plugin/ around the engine.

    python tools/build_plugin.py OUT          (OUT must not exist or be empty)

A plugin catalog entry points at a commit, and everything in that commit is read by the reviewer and checked by
`hermes plugins validate`. So the plugin gets a tree of its own, without the parts that only a separate
installation uses: the config map (it imports the core of Hermes), the memory map (it
runs a script of another plugin), the settings server, the scripts for cron.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOT_IN_PLUGIN = {"gen_config.py", "settings.py", "settings_schema.py", "codex_quota.py", "gen_memory_map.py", "memory-map.css", "memory-map.js"}
ENGINE = ("hermes_dashboard/**/*.py", "hermes_dashboard/locales/*.json", "assets/*")


def version() -> str:
    """The newest release of the changelog: the one place that names it."""
    return re.search(r"^## v(\d+\.\d+\.\d+)", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M).group(1)


def tree() -> dict[str, bytes]:
    """{path in the plugin: content}"""
    out = {p.relative_to(ROOT / "plugin").as_posix(): p for p in (ROOT / "plugin").rglob("*") if p.is_file()}
    out.update({p.relative_to(ROOT).as_posix(): p for pattern in ENGINE for p in ROOT.glob(pattern) if p.name not in NOT_IN_PLUGIN})
    out["LICENSE"] = ROOT / "LICENSE"
    found = {}
    for name, path in out.items():
        if "__pycache__" in path.parts:
            continue
        data = path.read_bytes()
        if path.suffix != ".ico":
            data = data.replace(b"\r\n", b"\n")
        if name in ("plugin.yaml", "dashboard/manifest.json"):
            data = data.replace(b'"0.0.0"', f'"{version()}"'.encode())
        found[name] = data
    return found


def write(folder: Path) -> None:
    if folder.exists() and any(folder.iterdir()):
        raise SystemExit(f"{folder} is not empty")
    for name, data in tree().items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    write(Path(sys.argv[1]))
