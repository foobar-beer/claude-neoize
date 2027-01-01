#!/usr/bin/env python3
"""scripts/wf only runs craftline's wf. Links made to it before the move must keep working in the Bash tool,
where craftline's bin/ is later on PATH. In a plain terminal only `claude plugin list` knows its place."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WF = """#!/bin/sh
echo "$0"
for a in "$@"; do printf '<%s>\\n' "$a"; done
pwd; echo "$MARK"; cat; echo "on stderr" >&2
exit 7
"""


class TestForwarder(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.link = self.folder("local-bin")
        os.symlink(os.path.join(ROOT, "scripts", "wf"), os.path.join(self.link, "wf"))
        self.claude = self.folder("claude-bin")
        self.plugins([])

    def folder(self, *parts):
        path = os.path.join(self.tmp, *parts)
        os.makedirs(path, exist_ok=True)
        return path

    def script(self, path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o755)
        return path

    def plugin(self, folder, name="craftline", wf=True):
        """An installed plugin. Returns its bin folder."""
        with open(os.path.join(self.folder(folder, ".claude-plugin"), "plugin.json"), "w", encoding="utf-8") as fh:
            json.dump({"name": name}, fh)
        if wf:
            self.script(os.path.join(self.folder(folder, "bin"), "wf"), WF)
        return os.path.join(self.tmp, folder, "bin")

    def plugins(self, entries):
        """What `claude plugin list --json` prints."""
        listing = os.path.join(self.tmp, "list.json")
        with open(listing, "w", encoding="utf-8") as fh:
            json.dump([dict(e, installPath=os.path.join(self.tmp, e["at"])) if "at" in e else e for e in entries], fh)
        self.script(os.path.join(self.claude, "claude"),
                    f'#!/bin/sh\n[ "$*" = "plugin list --json" ] && cat "{listing}"\n')

    def run_wf(self, *argv, path=()):
        here = os.path.dirname(sys.executable)
        env = dict(os.environ, MARK="kept", PATH=os.pathsep.join([self.link, *path, here, "/usr/bin", "/bin"]))
        return subprocess.run(["wf", *argv], env=env, cwd=self.tmp, input="from stdin\n", text=True,
                              capture_output=True, timeout=20)

    def assertRan(self, wf, proc, *argv):
        args = "".join(f"<{a}>\n" for a in argv)
        self.assertEqual(proc.stdout, f"{wf}\n{args}{self.tmp}\nkept\nfrom stdin\n", proc.stderr)
        self.assertEqual((proc.returncode, proc.stderr), (7, "on stderr\n"))

    def test_bash_tool_everything_passes_through(self):
        bin_ = self.plugin("cache")
        argv = ["evidence", "--ref", 'says "hi"\n$x  *', "", "ěšč"]
        self.assertRan(f"{bin_}/wf", self.run_wf(*argv, path=[bin_]), *argv)

    def test_terminal_asks_claude_code_and_prefers_the_enabled_version(self):
        self.plugin("old", wf=False)
        self.plugin("disabled")
        bin_ = self.plugin("new")
        self.plugins([{"id": "neoize@foobar-beer", "enabled": True, "at": "neoize"}, {"id": "x@builtin"},
                      {"id": "craftline@craftline", "version": "0.2.2", "enabled": True, "at": "old"},
                      {"id": "craftline@craftline", "version": "0.4.0", "enabled": False, "at": "disabled"},
                      {"id": "craftline@craftline", "version": "0.3.0", "enabled": True, "at": "new"}])
        self.assertRan(f"{bin_}/wf", self.run_wf("status", path=[self.claude]), "status")

    def test_only_craftlines_wf_is_run_and_two_links_do_not_loop(self):
        second = self.folder("second-bin")
        copy = self.folder("neoize-copy", "scripts")
        shutil.copy(os.path.join(ROOT, "scripts", "wf"), copy)
        os.symlink(os.path.join(copy, "wf"), os.path.join(second, "wf"))
        other = self.plugin("other-tool", name="other")
        proc = self.run_wf("status", path=[second, self.link, other, self.claude])
        self.assertEqual((proc.returncode, proc.stdout), (127, ""))
        bin_ = self.plugin("cache")
        self.assertRan(f"{bin_}/wf", self.run_wf("status", path=[second, other, bin_]), "status")

    def assertRefused(self, reason, *commands, path):
        """One line with the reason, then exactly these commands in this order, each on its own line."""
        proc = self.run_wf("status", path=path)
        self.assertEqual((proc.returncode, proc.stdout), (127, ""))
        first, *rest = proc.stderr.splitlines()
        self.assertIn("wf moved from neoize to the craftline plugin", first)
        self.assertIn(reason, first)
        self.assertEqual(rest, ["  " + command for command in commands])

    def test_without_a_usable_craftline_it_says_what_to_do(self):
        self.assertRefused("not installed", "claude plugin marketplace add foobar-beer/claude-craftline",
                           "claude plugin marketplace update craftline",
                           "claude plugin install craftline@craftline", path=[self.claude])
        self.plugin("old", wf=False)
        self.plugins([{"id": "craftline@craftline", "version": "0.2.2", "enabled": True, "at": "old"}])
        self.assertRefused("0.2.2 is too old", "claude plugin marketplace update craftline",
                           "claude plugin update craftline@craftline", path=[self.claude])
        self.script(os.path.join(self.claude, "claude"), "#!/bin/sh\necho broken; exit 1\n")
        self.assertRefused("did not say where", path=[self.claude])
        if not shutil.which("claude", path="/usr/bin:/bin"):
            self.assertRefused("did not say where", path=[])


if __name__ == "__main__":
    unittest.main()
