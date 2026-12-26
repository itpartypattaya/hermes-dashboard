"""The tests take away what they put on the disk.

The requirement, from a computer where it went wrong: a run left hundreds of folders in the temporary folder, and after two
days of work there were fifty thousand. A run may use the disk as it likes, but when it is over nothing of it is left.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent


class AfterARun(unittest.TestCase):
    def test_the_temporary_folder_is_as_empty_as_before(self):
        """A home with a database that was open, a build in a process of its own, and a test that fails on the way."""
        with tempfile.TemporaryDirectory(prefix="hd-after-") as tmp:
            broken = Path(tmp) / "code" / "test_broken.py"
            broken.parent.mkdir()
            broken.write_text("import unittest\nfrom test_engine import make_home\n\nclass T(unittest.TestCase):\n"
                              "    def test(self):\n        make_home()\n        self.fail('as it happens')\n", encoding="utf-8")
            used = Path(tmp) / "temp"
            used.mkdir()
            env = dict(os.environ, TEMP=str(used), TMP=str(used), TMPDIR=str(used), PYTHONPATH=os.pathsep.join((str(broken.parent), str(TESTS))),
                       PYTHONDONTWRITEBYTECODE="1")
            ran = subprocess.run([sys.executable, "-m", "unittest", "test_broken", "test_honest_numbers"], cwd=TESTS, env=env,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
            self.assertRegex(ran.stderr, r"FAILED \(failures=1\b", ran.stderr[-1500:])
            self.assertEqual(sorted(p.name for p in used.iterdir()), [])
            self.assertNotIn("in atexit", ran.stderr, "a folder that is gone already is no trouble")

    def test_a_folder_is_asked_for_where_it_is_taken_away(self):
        """`mkdtemp` leaves its folder to the caller, and that is how they piled up."""
        alone = [f"{p.name}:{n}" for p in sorted(TESTS.glob("*.py")) if p.name not in ("scratch.py", Path(__file__).name)
                 for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if re.search(r"\bmkdtemp\(", line)]
        self.assertEqual(alone, [], "use scratch.folder()")


if __name__ == "__main__":
    unittest.main()
