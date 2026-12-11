"""The 'all' extra pins the same tool versions as the requirements files the tests and the
Action install."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIN = re.compile(r'^\s*"?([A-Za-z0-9_.-]+)==([^"\s,]+)"?,?\s*$')


def pins(lines):
    return dict(m.groups() for m in map(PIN.match, lines) if m)


def extra():
    """The lines of the 'all = [ ... ]' list in pyproject.toml (Python 3.9 has no tomllib)."""
    text = (ROOT / "pyproject.toml").read_text()
    block = re.search(r"^all = \[\n(.*?)^\]", text, re.M | re.S)
    assert block, "pyproject.toml has no 'all' extra"
    return block.group(1).splitlines()


class ExtraTests(unittest.TestCase):
    def test_extra_matches_requirements_files(self):
        tools = pins((ROOT / "requirements-tools.txt").read_text().splitlines())
        test = pins((ROOT / "requirements-test.txt").read_text().splitlines())
        self.assertEqual(pins(extra()), dict(tools, **test))
        self.assertEqual(len(pins(extra())), 5)


if __name__ == "__main__":
    unittest.main()
