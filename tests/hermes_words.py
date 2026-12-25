"""What `hermes auth list` and `hermes usage --json` print, in the words of the core, and a `hermes` that prints it.

The lines are the core's own (hermes_cli/auth_commands.py, hermes_cli/subcommands/usage.py, v1.1.1); the contract
tests check that a real Hermes still writes them this way.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

# The machine that runs the tests may have a Hermes of its own on PATH: a build of a made-up home must never start it.
os.environ["HERMES_DASHBOARD_HERMES_CLI"] = "off"

LIMIT = " rate-limited usage_limit_reached (429) ({left} left)"
REJECTED = " auth failed invalid_token (401) (re-auth may be required)"
SIGNED_OUT = " signed out invalid_grant (left rotation; sign in again)"
READY = " rate-limited usage_limit_reached (429) (ready to retry)"
NO_TIME = " exhausted (402)"
NOTICE = "Claude Code and Codex CLI logins on this machine are not used. Run `hermes auth add` to add one.\n"


def auth_list(**pools) -> str:
    """The whole command: every provider with its keys, each given by the words after its source ("" = it works)."""
    out = ""
    for provider, rows in pools.items():
        provider = provider.replace("_", "-")
        out += f"{provider} ({len(rows)} credentials):\n"
        for i, status in enumerate(rows, 1):
            label = "owner.name@example.com" if i == 1 else "SPARE_KEY"
            out += f"  #{i}  {label:<20} {'oauth':<7} id=0e4a3{i} priority={i - 1} device_code{status} {'←' if i == 1 else ''}".rstrip() + "\n"
        out += "\n"
    return out + NOTICE


def usage(provider="openai-codex", windows=(), details=(), plan="Plus", reason=None, at=None) -> str:
    """`hermes usage --provider X --json`; windows are (label, used percent, reset epoch or None)."""
    def iso(epoch):
        return None if epoch is None else time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(epoch))
    return json.dumps({"provider": provider, "source": "usage_api", "title": "Account limits", "plan": plan,
                       "fetched_at": iso(time.time() if at is None else at),
                       "windows": [{"label": n, "used_percent": u, "resets_at": iso(r), "detail": None} for n, u, r in windows],
                       "details": list(details), "unavailable_reason": reason}, indent=2)


def no_usage(provider: str, why: str) -> str:
    return f"No account usage available for provider '{provider}': {why}.\n"


NO_ENDPOINT = "the provider has no usage endpoint"
COOLING = "every configured credential is cooling down or disabled"


def install(home: Path, answers: dict) -> Path:
    """A `hermes` in the agent's own venv. `answers`: the arguments as one string -> (exit code, stdout, stderr).
    What it was asked, and the keys it saw, are kept in asked-*.json; an unknown question is an argparse error, as in an old core."""
    bin_dir = home / "hermes-agent" / "venv" / ("Scripts" if os.name == "nt" else "bin")
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
    script = bin_dir / "fake_hermes.py"
    script.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "here = Path(__file__).parent\n"
        "asked = ' '.join(sys.argv[1:])\n"
        "keys = [k for k in os.environ if k.endswith('_KEY')]\n"
        "note = Path(os.environ['HERMES_HOME']) / f'asked-{os.getpid()}.json'\n"       # two run at once
        "note.write_text(json.dumps([asked, keys]), encoding='utf-8')\n"
        "code, out, err = json.loads((here / 'answers.json').read_text(encoding='utf-8')).get(\n"
        "    asked, (2, '', \"hermes: error: argument command: invalid choice: 'usage'\\n\"))\n"
        "sys.stdout.buffer.write(out.encode('utf-8'))\n"
        "sys.stderr.buffer.write(('the dependency environment is built for another Python\\n' + err).encode('utf-8'))\n"
        "raise SystemExit(code)\n", encoding="utf-8")
    if os.name == "nt":
        cli = bin_dir / "hermes.cmd"
        cli.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        cli = bin_dir / "hermes"
        cli.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        cli.chmod(0o755)
    return cli


def keys(home: Path, **pools) -> None:
    """Leave the status file a collector writes after reading this `auth list`; for the tests of the page."""
    from hermes_dashboard import provider_status
    found = provider_status.parse_auth_list(auth_list(**pools), time.time())
    provider_status.save(home / "cache" / provider_status.FILE, {
        name: {"asked_at": time.time(), "state_at": time.time(), **state} for name, state in found.items()})
