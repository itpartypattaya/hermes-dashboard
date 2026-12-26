"""Backend of the Agent pages: starts the build and hands the finished pages over.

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
LANGUAGES = ("en", "ru", "zh")
TIMEOUT_S = 600
OLD_S = 900                 # a page older than this is built anew when it is opened
# Names of variables that may hold a key or an address with one in it; hermes_dashboard/config.py has the same idea.
SECRET = re.compile("KEY|TOKEN|SECRET|PASS|CREDENTIAL|AUTH|COOKIE|SESSION|DSN|WEBHOOK|DATABASE_URL|_PAT$|^PYTHON(?!HOME)|^HERMES_DASHBOARD_(?!HERMES_CLI$)"
                    "|^SSH_|^AWS_|^AZURE_|^GCP_|^GITHUB_|^GH_", re.I)

_lock = threading.Lock()
_building: set = set()      # folders of the profiles whose pages are being built now
_failed: dict = {}          # folder -> why the last build gave no pages


def _built_at(data: Path) -> float:
    try:
        return (data / "pages" / "index.html").stat().st_mtime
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


def _build(data: Path, env: dict) -> None:
    why = ""
    try:
        done = subprocess.run(
            [sys.executable, "-m", "hermes_dashboard.build", "--embedded", str(data)], env=env,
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
            _building.discard(data)
            _failed.pop(data, None)
            if why:
                _failed[data] = why


class AgentPages:
    def build_router(self, services: DashboardServices) -> APIRouter:
        routes = APIRouter()

        def own() -> Services:
            try:
                return services.services
            except RuntimeError as error:       # switched off for the agent the reader looks at
                raise HTTPException(409, str(error)) from error

        def state(data: Path) -> dict:
            built = _built_at(data)
            with _lock:
                return {"built_at": built, "old": time.time() - built > OLD_S, "building": data in _building, "error": _failed.get(data, "")}

        @routes.get("/status")
        def status() -> dict:
            return state(own().data_dir)

        @routes.post("/rebuild")
        def rebuild() -> dict:
            mine = own()
            data, env = mine.data_dir, _environment(mine)
            data.mkdir(parents=True, exist_ok=True)
            data.chmod(0o700)       # the pages name chats and jobs
            with _lock:
                start = data not in _building
                _building.add(data)
            if start:
                threading.Thread(target=_build, args=(data, env), name="agent-pages", daemon=True).start()
            return state(data)

        @routes.get("/page/{name}")
        def page(name: str, lang: str = "en") -> dict:
            if name not in PAGES or lang not in LANGUAGES:
                raise HTTPException(404, "No such page")
            data = own().data_dir
            now = state(data)       # before the page: a build that ends in between is then fetched once more, not missed
            try:
                html = (data / "pages" / (f"{name}.html" if lang == "en" else f"{name}.{lang}.html")).read_text(encoding="utf-8")
            except OSError:
                html = ""
            return {**now, "html": html}

        return routes


dashboard_backend = AgentPages()
