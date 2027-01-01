#!/usr/bin/env python3
"""Every command of this plugin that a text in this repo names is one that the plugin registers.

Claude Code registers a skill under the name of its folder, so the folder skills/neoize-init is the command
/neoize:neoize-init. The changelog is history and is not checked.
"""
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMMANDS = {name for name in os.listdir(os.path.join(ROOT, "skills"))
            if os.path.isfile(os.path.join(ROOT, "skills", name, "SKILL.md"))}
PREFIXED = re.compile(r"(?<![\w.}-])/neoize:\s*([\w-]+)")
UNPREFIXED = re.compile(r"(?<![\w./:}-])/(%s)(?![\w/-])" % "|".join(sorted(COMMANDS)))


def wrong_names(text):
    """(line, name) of every command that is not registered or that lacks the plugin prefix."""
    found = [m for m in PREFIXED.finditer(text) if m.group(1) not in COMMANDS]
    found += UNPREFIXED.finditer(text)
    return [(text.count("\n", 0, m.start()) + 1, m.group(0)) for m in found]


class TestCommandNames(unittest.TestCase):
    def test_every_named_command_exists(self):
        files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        wrong = []
        for path in files.splitlines():
            if path == "CHANGELOG.md" or path.endswith(".png"):
                continue
            with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
                wrong += [f"{path}:{line}: {name}" for line, name in wrong_names(fh.read())]
        if wrong:
            self.fail("not a registered command:\n" + "\n".join(wrong) + "\nthe plugin registers:\n"
                      + "\n".join(f"/neoize:{name}" for name in sorted(COMMANDS)))


if __name__ == "__main__":
    unittest.main()
