"""Backend of the dashboard: starts the build and hands the finished pages over.

The engine (hermes_dashboard/, beside this folder) runs as a process of its own: it keeps the language and the
settings in globals, and a build takes many seconds. It writes only into the folder Hermes gives this plugin.
"""
import importlib.util
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from hermes_sdk.services import DashboardServices, Services

ROOT = Path(__file__).resolve().parent.parent
PAGES = ("index", "connectors")
TIMEOUT_S = 600
OLD_S = 900                 # a page older than this is built anew when it is opened
# Names of variables that may hold a key or an address with one in it; hermes_dashboard/config.py has the same idea.
SECRET = re.compile("KEY|TOKEN|SECRET|PASS|CREDENTIAL|AUTH|COOKIE|SESSION|DSN|WEBHOOK|DATABASE_URL|_PAT$|^PYTHON(?!HOME)|^HERMES_DASHBOARD_(?!HERMES_CLI$)"
                    "|^SSH_|^AWS_|^AZURE_|^GCP_|^GITHUB_|^GH_", re.I)

# A build makes the pages of one language, the one Hermes is in: all of them would take many times as long.
_lock = threading.Lock()
_building: set = set()      # (folder of the profile, language) of the pages that are being built or wait for their turn
_failed: dict = {}          # the same -> why the last build gave no pages
_turns: dict = {}           # folder -> the lock of its builds: they share the history and the readings of the quota


def _languages() -> set:
    """Looked up each time: the engine is updated on the disk while this module stays in the memory of a service that goes on."""
    return {"en", *(p.stem for p in (ROOT / "hermes_dashboard" / "locales").glob("*.json"))}


def _file(data: Path, name: str, lang: str) -> Path:
    if name not in PAGES or lang not in _languages():
        raise HTTPException(404, "No such page")
    return data / "pages" / (f"{name}.html" if lang == "en" else f"{name}.{lang}.html")


def _built_at(data: Path, lang: str) -> float:
    try:
        return _file(data, "index", lang).stat().st_mtime
    except OSError:
        return 0.0


def _yaml_library() -> list:
    """Hermes may keep its libraries apart from its Python. The build can use one of them, to read config.yaml."""
    for module in ("yaml", "ruamel.yaml"):
        try:
            found = importlib.util.find_spec(module)
        except ModuleNotFoundError:     # no `ruamel` to look for `yaml` in
            continue
        if found and found.origin:
            return [str(Path(found.origin).parents[module.count(".") + 1])]
    return []


def _environment(own: Services) -> dict:
    """What the build needs of this process. The keys of the agent are not part of it."""
    env = {name: value for name, value in os.environ.items() if not SECRET.search(name)}
    env.update(HERMES_HOME=str(own.profile_home), PYTHONPATH=os.pathsep.join([str(ROOT), *_yaml_library()]), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
               HERMES_DASHBOARD_GATEWAY="active" if own.process_role == "gateway" else "unknown")
    for name in ("hermes", "hermes.exe", "hermes.cmd"):     # the one that belongs to this very Hermes
        if (Path(sys.executable).parent / name).is_file():
            env["HERMES_DASHBOARD_HERMES_CLI"] = str(Path(sys.executable).parent / name)
    if key := own.secrets.get("ANTHROPIC_ADMIN_KEY"):
        env["ANTHROPIC_ADMIN_KEY"] = key
    return env


def _keep_log(data: Path, text: str) -> None:
    try:
        (data / "build.log").write_text(text, encoding="utf-8")
    except OSError:
        pass                        # the pages are there, and the last line of the log goes to the reader anyway


def _build(data: Path, lang: str, env: dict, turn: threading.Lock) -> None:
    why = ""
    try:
        with turn:
            done = subprocess.run(
                [sys.executable, "-m", "hermes_dashboard.build", "--embedded", str(data), "--lang", lang], env=env,
                cwd=ROOT, stdin=subprocess.DEVNULL,     # not where Hermes was started: Python looks for modules there first
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        _keep_log(data, done.stderr)
        if done.returncode:
            why = (done.stderr.strip().splitlines() or [f"exit code {done.returncode}"])[-1][:300]
    except Exception as error:      # whatever it was, the reader is waiting for a page or for a reason
        why = f"{type(error).__name__}: {error}"[:300]
    finally:
        with _lock:
            _building.discard((data, lang))
            _failed.pop((data, lang), None)
            if why:
                _failed[data, lang] = why


class AgentPages:
    def build_router(self, services: DashboardServices) -> APIRouter:
        routes = APIRouter()

        def own() -> Services:
            try:
                return services.services
            except RuntimeError as error:       # switched off for the agent the reader looks at
                raise HTTPException(409, str(error)) from error

        def state(data: Path, lang: str) -> dict:
            built = _built_at(data, lang)
            with _lock:
                return {"built_at": built, "old": time.time() - built > OLD_S, "building": (data, lang) in _building, "error": _failed.get((data, lang), "")}

        @routes.get("/status")
        def status(lang: str = "en") -> dict:
            return state(own().data_dir, lang)

        @routes.post("/rebuild")
        def rebuild(lang: str = "en") -> dict:
            mine = own()
            data, env = mine.data_dir, _environment(mine)
            _file(data, "index", lang)      # a language there is
            data.mkdir(parents=True, exist_ok=True)
            data.chmod(0o700)       # the pages name chats and jobs
            with _lock:
                start = (data, lang) not in _building
                _building.add((data, lang))
                turn = _turns.setdefault(data, threading.Lock())
            if start:
                threading.Thread(target=_build, args=(data, lang, env, turn), name="agent-pages", daemon=True).start()
            return state(data, lang)

        @routes.get("/page/{name}")
        def page(name: str, lang: str = "en") -> dict:
            data = own().data_dir
            file = _file(data, name, lang)
            now = state(data, lang)     # before the page: a build that ends in between is then fetched once more, not missed
            try:
                html = file.read_text(encoding="utf-8")
            except OSError:
                html = ""
            return {**now, "html": html}

        return routes


dashboard_backend = AgentPages()
