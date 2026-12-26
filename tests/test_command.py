"""The command and its old name.

What an installation needs that was there before the new name: its line in the crontab and its service call
bin/hermes-dashboard, and an update is a `git pull`. Nothing of that may stop.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import hermes_words  # noqa: E402,F401 — no Hermes of this machine is asked
from hermes_dashboard.config import Config, set_current  # noqa: E402

BOTH = ("hermes-agent-dashboard", "hermes-dashboard")


def bash() -> str | None:
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")       # the `bash` of Windows itself is the one of WSL, which may have no system in it
    beside = [folder / "bin" / "bash.exe" for folder in Path(git).parents] if git else []
    return next((str(path) for path in beside if path.is_file()), None)


class TheCommand(unittest.TestCase):
    BASH = bash()

    def run_it(self, name: str, *args: str):
        return subprocess.run([self.BASH, str(ROOT / "bin" / name), *args], capture_output=True, text=True, encoding="utf-8", timeout=60,
                              env={**os.environ, "HERMES_DASHBOARD_PYTHON": sys.executable})

    @unittest.skipUnless(BASH, "the command is a shell script")
    def test_both_names_do_the_same(self):
        for args in (("build", "--help"), ("settings", "--help"), ("nonsense",)):
            new, old = (self.run_it(name, *args) for name in BOTH)
            self.assertEqual(new.returncode, 2 if args == ("nonsense",) else 0, new.stderr)
            self.assertIn("hermes-agent-dashboard", new.stdout + new.stderr)
            self.assertEqual((old.returncode, old.stdout, old.stderr), (new.returncode, new.stdout, new.stderr), args)

    @unittest.skipUnless(BASH, "the command is a shell script")
    def test_an_argument_with_a_space_arrives_whole(self):
        with tempfile.TemporaryDirectory(prefix="hd test ") as tmp:
            broken = os.path.join(tmp, "broken settings.json")
            with open(broken, "w", encoding="utf-8") as file:
                file.write('{"agent": ')
            for name in BOTH:
                done = self.run_it(name, "build", "--config", broken)
                self.assertNotEqual(done.returncode, 0, name)
                self.assertIn(f"cannot read {broken}", done.stderr, name)

    def test_both_can_be_started(self):
        listed = subprocess.run(["git", "ls-files", "-s", "bin"], cwd=ROOT, capture_output=True, text=True)
        if listed.returncode or not listed.stdout:
            self.skipTest("not a checkout")
        modes = {line.split("\t")[1]: line.split()[0] for line in listed.stdout.splitlines()}
        self.assertEqual(modes, {f"bin/{name}": "100755" for name in BOTH})


class TheScheduleOfTheBuild(unittest.TestCase):
    def test_the_line_of_the_crontab_has_a_name_under_either(self):
        cfg = Config({})
        set_current(cfg)
        self.addCleanup(set_current, Config())
        for name in BOTH:
            hit = [job for job in cfg.get("cron.system_jobs") if job["match"] in f"$HOME/.hermes/{name}/bin/{name} build"]
            self.assertEqual([job["label"]["en"] for job in hit], ["Dashboard regeneration"], name)


if __name__ == "__main__":
    unittest.main()
