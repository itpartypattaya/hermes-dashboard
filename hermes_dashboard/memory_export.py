"""The export of the memory map in a separate installation: runs memory_map.py of the holographic plugin.

The plugin inside Hermes comes without this file: there the same document is the answer of a command, `hermes holographic map`.
"""
from __future__ import annotations

import builtins
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

from .config import Config, child_environment
from .gen_memory_map import MapUnavailable, _tz


def _python(cfg: Config) -> str:
    """memory_map.python, else the agent's venv (the plugin's own deps), else ours."""
    explicit = str(cfg.get("memory_map.python", "") or "")
    if explicit:
        return str(cfg.path_in_home(explicit))
    venv = cfg.venv_python
    if venv and Path(venv).is_file():
        return venv
    return sys.executable


def command(cfg: Config) -> list[str]:
    plugin = str(cfg.get("memory_map.plugin_dir", "") or "")
    if not plugin:
        raise MapUnavailable("not_configured")
    script = cfg.path_in_home(plugin) / "memory_map.py"
    if not script.is_file():
        raise MapUnavailable("no_plugin", str(script))
    store = cfg.path_in_home(str(cfg.get("memory_map.store", "memory_store.db") or "memory_store.db"))
    if not store.is_file():
        raise MapUnavailable("no_store", str(store))
    cmd = [_python(cfg), str(script), "--store", str(store), "--json", f"--tz={_tz(cfg)}"]
    settings = Path(cfg.home) / "config.yaml"
    if settings.is_file():  # the search settings that order a contradiction's two sides
        cmd += ["--config", str(settings)]
    if cfg.get("memory_map.dreaming", True):
        cmd += ["--hermes-home", str(cfg.home)]
    return cmd


def _run(cmd: list[str], env: dict, timeout: float) -> tuple[int, bytes, bytes]:
    """(returncode, stdout, stderr). On POSIX the exporter gets a process group of its own, so a timeout stops
    what a wrapper in memory_map.python (uv run, a shell script) started too, not only the wrapper."""
    posix = os.name == "posix"
    with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=posix) as p:
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if posix:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    p.kill()
            else:
                p.kill()
            p.communicate()
            raise
    return p.returncode, out, err


_ERROR_NAME = re.compile(r"^(?:sqlite3\.)?([A-Za-z]+)(?::|$)")


def _known_error(name: str) -> bool:
    """A Python built-in exception class or one of sqlite3's: a name the exporter cannot make up from stored text."""
    cls = getattr(builtins, name, None)
    if isinstance(cls, type) and issubclass(cls, BaseException):
        return True
    import sqlite3
    cls = getattr(sqlite3, name, None)
    return isinstance(cls, type) and issubclass(cls, BaseException)


def _stderr_kind(err: bytes) -> str:
    """What the build log may say about a failed export: the error's class, never its message. A message can
    hold a stored text (a ValueError raised on a value read from the store), and the log is not behind the
    password."""
    lines = [ln.strip() for ln in err.decode("utf-8", "replace").splitlines() if ln.strip()]
    m = _ERROR_NAME.match(lines[-1]) if lines else None
    if m and _known_error(m.group(1)):
        return m.group(1)
    if lines and lines[-1].startswith("memory_map:"):
        return "memory_map error"
    return f"stderr {len(err)} bytes"


def run(cfg: Config) -> bytes:
    """What the exporter printed, or MapUnavailable."""
    timeout = cfg.number("memory_map.timeout_s", 60, float)
    cmd = command(cfg)
    try:
        # The exporter is the plugin's code: it gets the agent home, not the dashboard's own credentials.
        rc, out, err = _run(cmd, child_environment(cfg.home, credentials=False), timeout)
    except subprocess.TimeoutExpired:
        raise MapUnavailable("timeout", f"after {timeout:g} s", timeout) from None
    except OSError as e:
        raise MapUnavailable("not_run", type(e).__name__) from None
    if rc != 0:
        raise MapUnavailable("exit", f"rc={rc} {_stderr_kind(err)}", rc)
    return out
