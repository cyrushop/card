"""Checks on deploy/deploy.sh that do not need a Google Cloud account."""
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "deploy", "deploy.sh")
SETUP = os.path.join(HERE, "..", "deploy", "setup-github-deploy.sh")
WORKFLOW = os.path.join(HERE, "..", ".github", "workflows", "deploy.yml")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class DeployScript(unittest.TestCase):
    def setUp(self):
        with open(SCRIPT, encoding="utf-8") as f:
            self.text = f.read()

    def test_env_var_delimiter_cannot_appear_in_emails(self):
        # gcloud reads "^X^A=1XB=2" as two variables split on X. The value of ALLOWED_EMAILS is a
        # comma-separated list of addresses, so X must be neither "@" nor "," (the first deploy failed
        # with "Bad syntax for dict arg: [gmail.com]" when X was "@").
        found = re.findall(r'--set-env-vars\s+"\^(.)\^([^"]*)"', self.text)
        self.assertTrue(found, "the service deploy sets its variables with a custom delimiter")
        for delim, body in found:
            self.assertNotIn(delim, "@,.-_+", f"delimiter {delim!r} can occur in an email address")
            parts = body.split(delim)
            self.assertEqual([p.split("=", 1)[0] for p in parts], ["OPCG_DATA", "ALLOWED_EMAILS"])
            emails = parts[1].split("=", 1)[1].replace("$EMAIL", "a.b@gmail.com,c@gmail.com")
            self.assertEqual(emails.split(","), ["a.b@gmail.com", "c@gmail.com"])

    def test_build_account_gets_the_builder_role_before_deploying(self):
        # The first real deploy stopped with "...-compute@developer.gserviceaccount.com does not have
        # storage.objects.get access": source builds need roles/run.builder on that account.
        grant = self.text.find("--role=roles/run.builder")
        deploy = self.text.find('gcloud run deploy "$SERVICE"')
        self.assertGreater(grant, 0)
        self.assertLess(grant, deploy, "the role must be granted before the service is built")
        self.assertIn('-compute@developer.gserviceaccount.com"', self.text)

    def test_iap_is_switched_on_and_can_reach_the_service_for_every_account_type(self):
        # A personal account once ended at Cloud Run's own 403 page: IAP had not been switched on,
        # and the IAP service agent was only allowed to call the service in Workspace mode.
        deploy = self.text[self.text.find('gcloud run deploy "$SERVICE"'):]
        self.assertIn("--iap", deploy[:deploy.find("--set-env-vars")])
        invoker = self.text.find("gcp-sa-iap.iam.gserviceaccount.com")
        self.assertGreater(invoker, 0)
        self.assertLess(invoker, self.text.find('if [ "$IAP_SETUP" = console ]'),
                        "the IAP agent must get run.invoker before (outside) the account-type branch")

    def test_personal_accounts_are_asked_for_a_custom_oauth_client(self):
        # With the Google-managed client, IAP said "You don't have access" to the allowed Gmail account.
        self.assertIn("oauthSettings.clientId", self.text)
        self.assertIn("gcloud iap settings set", self.text)
        self.assertIn("handleRedirect", self.text)

    def test_old_images_are_cleaned_up_without_stopping_the_deploy(self):
        start = self.text.find("set-cleanup-policies")
        self.assertGreater(start, 0)
        line_end = self.text.find("rm -f", start)
        self.assertIn("|| echo", self.text[start:line_end], "a failed cleanup setting must not stop the deploy")
        self.assertIn('"keepCount": 2', self.text)


class GitHubDeploy(unittest.TestCase):
    """Automatic deploys from GitHub: keyless, main only, idle until set up."""

    def setUp(self):
        self.setup, self.flow = read(SETUP), read(WORKFLOW)

    def test_only_this_repository_and_its_main_branch_can_deploy(self):
        self.assertIn("assertion.repository=='${REPO}' && assertion.ref=='refs/heads/main'", self.setup)
        self.assertIn('REPO="${REPO:-cyrushop/card}"', self.setup)
        self.assertIn("attribute.repository/${REPO}", self.setup)

    def test_no_long_lived_key_is_made(self):
        self.assertNotIn("keys create", self.setup)
        self.assertNotIn("credentials_json", self.flow)
        self.assertIn("id-token: write", self.flow)

    def test_deploys_only_after_tests_pass_on_a_push_to_main(self):
        self.assertIn("workflows: [tests]", self.flow)
        self.assertIn("branches: [main]", self.flow)
        self.assertIn("github.event.workflow_run.conclusion == 'success'", self.flow)
        self.assertIn("github.event.workflow_run.event == 'push'", self.flow)
        # The tests workflow it waits for must really be called "tests".
        self.assertTrue(read(os.path.join(HERE, "..", ".github", "workflows", "tests.yml")).startswith("name: tests\n"))

    def test_does_nothing_until_the_settings_file_exists(self):
        self.assertIn("if [ ! -f deploy/github-deploy.env ]", self.flow)
        gated = [l for l in self.flow.splitlines() if l.strip().startswith("- uses: google-github-actions/")
                 or l.strip().startswith("- name: Deploy") or l.strip().startswith("- name: Run a full update")]
        self.assertEqual(len(gated), 4)
        self.assertEqual(self.flow.count("if: steps.cfg.outputs.ready == 'true'"), 5)

    def test_names_match_the_setup_script(self):
        self.assertIn('POOL="github"', self.setup)
        self.assertIn('PROVIDER="card-repo"', self.setup)
        self.assertIn('SA_NAME="github-deploy"', self.setup)
        self.assertIn("workloadIdentityPools/github/providers/card-repo", self.flow)
        self.assertIn("service_account: github-deploy@", self.flow)
        for key in ("GCP_PROJECT=", "GCP_PROJECT_NUMBER=", "GCP_REGION=", "GCP_SERVICE="):
            self.assertIn(key, self.setup)


class MacPillowOffer(unittest.TestCase):
    """The Mac launchers offer Pillow once, so card pictures are saved compressed."""

    def run_offer(self, answer, pip_ok):
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "py")
            # A Python without Pillow; "pip install" succeeds (and Pillow is then importable) or fails.
            with open(fake, "w") as f:
                f.write("#!/bin/bash\n"
                        "if [ \"$1\" = -m ]; then echo \"$@\" >> pip.log; %s; fi\n"
                        "[ -f pillow-installed ] && exit 0; exit 1\n" % ("touch pillow-installed; exit 0" if pip_ok else "exit 1"))
            os.chmod(fake, 0o755)
            script = os.path.join(HERE, "..", "tools", "mac_pillow.sh")
            out = subprocess.run(["bash", "-c", f'. "{script}" && offer_pillow "{fake}"'], cwd=tmp, input=answer + "\n",
                                 capture_output=True, text=True, timeout=30)
            pip = read(os.path.join(tmp, "pip.log")) if os.path.exists(os.path.join(tmp, "pip.log")) else ""
            return out.stdout, pip, os.path.exists(os.path.join(tmp, "data", ".no-pillow"))

    def test_yes_installs_pillow_for_this_user(self):
        out, pip, marker = self.run_offer("", pip_ok=True)
        self.assertIn("-m pip install --user", pip)
        self.assertIn("已安裝 Pillow", out)
        self.assertFalse(marker)

    def test_no_is_remembered(self):
        out, pip, marker = self.run_offer("n", pip_ok=True)
        self.assertEqual(pip, "")
        self.assertTrue(marker, "not asked again")

    def test_a_failed_install_keeps_the_app_working(self):
        out, pip, marker = self.run_offer("y", pip_ok=False)
        self.assertIn("未能安裝 Pillow", out)
        self.assertTrue(marker)

    def test_both_launchers_use_it(self):
        for name in ("OPCG-Start.command", "OPCG-Phone.command"):
            s = read(os.path.join(HERE, "..", name))
            self.assertIn('. tools/mac_pillow.sh && offer_pillow "$PY"', s)
            self.assertLess(s.index("offer_pillow"), s.index("serve.py --port"), "asked before the app starts")


class MacApp(unittest.TestCase):
    """tools/make_mac_app.sh: builds the Mac app (tested with a stand-in for macOS's osacompile)."""

    def build(self, folder_name):
        with tempfile.TemporaryDirectory() as tmp:
            home, bin_dir = os.path.join(tmp, "home"), os.path.join(tmp, "bin")
            root = os.path.join(tmp, folder_name)
            os.makedirs(bin_dir); os.makedirs(home); os.makedirs(os.path.join(root, "tools", "mac"))
            for rel in ("tools/make_mac_app.sh", "tools/mac_pillow.sh", "tools/mac/icon.png"):
                with open(os.path.join(HERE, "..", rel), "rb") as src, open(os.path.join(root, rel), "wb") as dst:
                    dst.write(src.read())
            with open(os.path.join(bin_dir, "osacompile"), "w") as f:
                f.write('#!/bin/bash\n[ "$1" = -s ] && [ "$2" = -o ] || exit 9\n'
                        'mkdir -p "$3/Contents/Resources" && cp "$4" "$3/Contents/Resources/main.applescript"\n')
            os.chmod(os.path.join(bin_dir, "osacompile"), 0o755)
            # Pillow counts as declined, so the test never asks a question.
            os.makedirs(os.path.join(root, "data")); open(os.path.join(root, "data", ".no-pillow"), "w").close()
            env = dict(os.environ, HOME=home, PATH=bin_dir + os.pathsep + os.environ["PATH"])
            out = subprocess.run(["bash", os.path.join(root, "tools", "make_mac_app.sh")], env=env,
                                 capture_output=True, text=True, timeout=60)
            script = os.path.join(home, "Applications", "OPCG 卡庫.app", "Contents", "Resources", "main.applescript")
            return out, read(script) if os.path.exists(script) else "", root

    def test_builds_a_stay_open_app_for_this_folder(self):
        out, script, root = self.build("card main's")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn('property appRoot : "%s"' % root, script, "the folder, even with a space and an apostrophe")
        # The server alone goes to the background, so the app does not wait and stops the right process.
        self.assertIn("&& { nohup ", script)
        self.assertIn("< /dev/null & echo $!; }", script)
        self.assertIn('do shell script "kill " & serverPID', script)
        self.assertIn("on quit", script)
        self.assertIn("--app=", script)
        self.assertIn("open location appURL", script, "default browser when Chrome is not there")

    def test_launcher_runs_the_builder(self):
        self.assertIn("bash tools/make_mac_app.sh", read(os.path.join(HERE, "..", "OPCG-MakeApp.command")))


class DownloadableMacApp(unittest.TestCase):
    """tools/build_mac_app.py: the zip people download, and the launcher inside it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.zip = os.path.join(self.tmp.name, "OPCG-Mac.zip")
        out = subprocess.run([sys.executable, os.path.join(HERE, "..", "tools", "build_mac_app.py"), self.zip],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)

    def tearDown(self):
        self.tmp.cleanup()

    def test_bundle(self):
        import plistlib
        import zipfile
        with zipfile.ZipFile(self.zip) as z:
            names = z.namelist()
            info = z.getinfo("OPCG 卡庫.app/Contents/MacOS/OPCG")
            plist = plistlib.loads(z.read("OPCG 卡庫.app/Contents/Info.plist"))
        self.assertEqual((info.external_attr >> 16) & 0o777, 0o755, "the launcher stays runnable after unzipping")
        self.assertEqual(plist["CFBundleExecutable"], "OPCG")
        self.assertRegex(plist["CFBundleShortVersionString"], r"^1\.\d+$")
        card = "OPCG 卡庫.app/Contents/Resources/card/"
        for need in ("serve.py", "app/index.html", "app/version.js", "bot/self_update.py", "bot/scrape_cards.py"):
            self.assertIn(card + need, names)
        self.assertFalse([n for n in names if "/card/data/" in n or "/card/tests/" in n or "__pycache__" in n])

    def test_launcher_installs_uses_card_main_data_and_quits(self):
        import socket
        import time
        import urllib.request
        import zipfile
        home = os.path.join(self.tmp.name, "home")
        os.makedirs(os.path.join(home, "card-main", "data"))
        with open(os.path.join(home, "card-main", "data", "collection.json"), "w") as f:
            f.write('{"owned": {"OP01-001": 5}}')
        app = os.path.join(self.tmp.name, "unz")
        with zipfile.ZipFile(self.zip) as z:
            z.extractall(app)
        launcher = os.path.join(app, "OPCG 卡庫.app", "Contents", "MacOS", "OPCG")
        os.chmod(launcher, 0o755)
        bin_dir = os.path.join(self.tmp.name, "bin"); os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "open"), "w") as f:  # stand-in for macOS's open
            f.write('#!/bin/bash\necho "$@" >> "%s"\n' % os.path.join(self.tmp.name, "open.log"))
        os.chmod(os.path.join(bin_dir, "open"), 0o755)
        # Stand-in for curl (every Mac has it; slim CI images may not): exit 0 when the server answers.
        with open(os.path.join(bin_dir, "curl"), "w") as f:
            f.write("#!%s\nimport sys, urllib.request\ntry:\n    urllib.request.urlopen(sys.argv[-1], timeout=1)\n"
                    "except Exception:\n    sys.exit(7)\n" % sys.executable)
        os.chmod(os.path.join(bin_dir, "curl"), 0o755)
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        env = dict(os.environ, HOME=home, PATH=bin_dir + os.pathsep + os.environ["PATH"], OPCG_PORT=str(port))
        out = subprocess.run(["bash", launcher], env=env, capture_output=True, text=True, timeout=60)
        base = "http://127.0.0.1:%d" % port
        try:
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("/app/", read(os.path.join(self.tmp.name, "open.log")), "the window was opened")
            state = urllib.request.urlopen(base + "/api/state", timeout=5).read().decode()
            self.assertIn("OP01-001", state, "the collection in ~/card-main/data is used")
            support = os.path.join(home, "Library", "Application Support", "OPCG 卡庫")
            self.assertTrue(os.path.isfile(os.path.join(support, "program", "serve.py")), "program installed")
        finally:
            urllib.request.urlopen(urllib.request.Request(base + "/api/quit", method="POST"), timeout=5).read()
        for _ in range(20):
            try:
                urllib.request.urlopen(base + "/app/", timeout=1)
                time.sleep(0.2)
            except OSError:
                break
        else:
            self.fail("關閉程式 did not stop the server")


if __name__ == "__main__":
    unittest.main(verbosity=2)
