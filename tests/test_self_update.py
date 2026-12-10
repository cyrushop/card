"""Run: python3 -I tests/test_self_update.py   (no network: GitHub is replaced by fixtures)"""
import io
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bot"))
import self_update as su  # noqa: E402

VER = "window.OPCG_VERSION = {{ number: '{}', date: '{}' }};\n"


def archive(files):
    """A GitHub-style zip: every path under card-main/."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("card-main/", "")
        for name, text in files.items():
            info = zipfile.ZipInfo("card-main/" + name)
            info.external_attr = (0o755 if name.endswith(".command") else 0o644) << 16
            z.writestr(info, text)
    return buf.getvalue()


class SelfUpdate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        for name, text in {"app/version.js": VER.format("1.35", "2026-11-25"), "app/app.js": "old",
                           "serve.py": "server", "data/collection.json": '{"owned": {"OP01-001": 3}}'}.items():
            path = os.path.join(self.root, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        self.remote = {"app/version.js": VER.format("1.36", "2026-12-10"), "app/app.js": "new", "serve.py": "server",
                       "OPCG-Start.command": "#!/bin/bash\n", "data/collection.json": "{}",
                       "../evil.txt": "x", "app/../../evil2.txt": "x"}
        self.saved = su.net.get
        su.net.get = self.fake_get

    def tearDown(self):
        su.net.get = self.saved
        self.tmp.cleanup()

    def fake_get(self, url, delay=1.0, binary=False, retries=3, referer=None):
        if url == su.VERSION_URL:
            return self.remote["app/version.js"]
        if url == su.ZIP_URL:
            return archive(self.remote)
        raise AssertionError(url)

    def read(self, name):
        with open(os.path.join(self.root, name)) as f:
            return f.read()

    def test_versions(self):
        self.assertEqual(su.parse_version(VER.format("1.35", "2026-11-25")), ("1.35", "2026-11-25"))
        self.assertGreater(su.version_key("1.100"), su.version_key("1.99"), "compared as numbers")
        self.assertEqual(su.local_version(self.root), ("1.35", "2026-11-25"))

    def test_check_changes_nothing(self):
        self.assertEqual(su.main(["--check"], root=self.root), 0)
        self.assertEqual(self.read("app/app.js"), "old")

    def test_update_replaces_the_program_and_keeps_your_data(self):
        self.assertEqual(su.main([], root=self.root), 0)
        self.assertEqual(self.read("app/app.js"), "new")
        self.assertEqual(su.local_version(self.root)[0], "1.36")
        self.assertEqual(self.read("data/collection.json"), '{"owned": {"OP01-001": 3}}', "data untouched")
        self.assertTrue(os.access(os.path.join(self.root, "OPCG-Start.command"), os.X_OK), "launchers stay runnable")
        parent = os.path.dirname(self.root)
        self.assertFalse(os.path.exists(os.path.join(parent, "evil.txt")), "nothing written outside the folder")
        self.assertFalse([n for n in os.listdir(self.root) if n.endswith(".part")])

    def test_up_to_date_does_nothing(self):
        self.remote["app/version.js"] = VER.format("1.35", "2026-11-25")
        self.assertEqual(su.main([], root=self.root), 0)
        self.assertEqual(self.read("app/app.js"), "old")

    def test_a_git_checkout_is_left_to_git(self):
        os.makedirs(os.path.join(self.root, ".git"))
        self.assertEqual(su.main([], root=self.root), 2)
        self.assertEqual(self.read("app/app.js"), "old")


if __name__ == "__main__":
    unittest.main(verbosity=2)
