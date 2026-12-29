"""Run: python3 -I tests/test_serve.py

Starts the server on a free local port with a temporary data folder and checks
what it serves and who it lets in.
"""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import serve  # noqa: E402


class ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        serve.DATA = cls.tmp.name
        serve.STATE = os.path.join(cls.tmp.name, "collection.json")
        os.makedirs(os.path.join(cls.tmp.name, "images"))
        os.makedirs(os.path.join(cls.tmp.name, "raw"))
        for name, text in [("cards.js", "window.OPCG_CARDS = {};"), ("pin.txt", "1234"),
                           ("images/OP01-001.png", "png"), ("images/manifest.json", "{}"), ("raw/1.html", "<html>")]:
            with open(os.path.join(cls.tmp.name, name), "w") as f:
                f.write(text)
        quiet = type("QuietHandler", (serve.Handler,), {"log_message": lambda *a: None})
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), quiet)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        serve.configure()  # open access unless a test sets otherwise

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        c.request(method, path, body=data, headers=headers or {})
        r = c.getresponse()
        out = (r.status, r.read().decode("utf-8", "replace"), dict(r.getheaders()))
        c.close()
        return out


class Files(ServerCase):
    def test_only_app_and_public_data_are_served(self):
        allowed = ["/app/", "/app/app.js", "/app/engine.js", "/app/compass.png", "/app/favicon.png", "/data/cards.js", "/data/images/OP01-001.png"]
        blocked = ["/serve.py", "/bot/net.py", "/tests/test_serve.py", "/README.md", "/data/pin.txt",
                   "/data/collection.json", "/data/images/manifest.json", "/data/raw/1.html",
                   "/app/../serve.py", "/app/%2e%2e/serve.py", "/data/../serve.py", "/.git/config"]
        for p in allowed:
            self.assertEqual(self.req("GET", p)[0], 200, p)
        for p in blocked:
            self.assertEqual(self.req("GET", p)[0], 404, p)
        self.assertEqual(self.req("GET", "/")[0], 302)

    def test_program_update_only_on_a_computer(self):
        self.assertIn("app-update", serve.BOTS)
        saved = dict(serve.BOTS)
        try:
            serve.drop_local_only_bots()
            self.assertNotIn("app-update", serve.BOTS)
            self.assertNotIn("app-check", serve.BOTS)
            self.assertIn("update", serve.BOTS, "card updates stay")
        finally:
            serve.BOTS.clear(); serve.BOTS.update(saved)

    def test_quit_stops_the_computer_version_only(self):
        quiet = type("QuietHandler", (serve.Handler,), {"log_message": lambda *a: None})
        srv = ThreadingHTTPServer(("127.0.0.1", 0), quiet)
        t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
        port = srv.server_address[1]

        def post(path):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("POST", path); r = c.getresponse(); r.read(); c.close()
            return r.status
        try:
            serve.CLOUD = True
            self.assertEqual(post("/api/quit"), 404, "online: no quit")
            serve.CLOUD = False
            self.assertEqual(post("/api/quit"), 200)
            t.join(5)
            self.assertFalse(t.is_alive(), "the server stopped")
        finally:
            serve.CLOUD = False
            srv.server_close()

    def test_new_versions_show_on_reload(self):
        # The program is checked with the server on every load; card pictures may be kept for a week.
        for p in ("/app/", "/app/app.js", "/app/version.js"):
            self.assertEqual(self.req("GET", p)[2].get("Cache-Control"), "no-cache", p)
        self.assertIn("max-age", self.req("GET", "/data/images/OP01-001.png")[2].get("Cache-Control", ""))
        self.assertEqual(self.req("GET", "/data/cards.js")[2].get("Cache-Control"), "no-store")

    def test_state_and_conflict(self):
        s, body, _ = self.req("PUT", "/api/state", {"owned": {"OP01-001": 2}})
        self.assertEqual(s, 200)
        rev = json.loads(body)["rev"]
        self.assertEqual(json.loads(self.req("GET", "/api/state")[1])["state"]["owned"], {"OP01-001": 2})
        # A second device still on the old revision gets the newer copy back instead of overwriting it.
        s, body, _ = self.req("PUT", "/api/state", {"owned": {}, "rev": rev - 1})
        self.assertEqual(s, 409)
        self.assertEqual(json.loads(body)["state"]["owned"], {"OP01-001": 2})


class GoogleAccounts(ServerCase):
    def test_iap_email_must_be_allowed(self):
        serve.configure(emails="Me@Example.com, partner@example.com")
        self.assertEqual(self.req("GET", "/app/")[0], 403)
        ok = {"X-Goog-Authenticated-User-Email": "accounts.google.com:me@example.com"}
        self.assertEqual(self.req("GET", "/app/", headers=ok)[0], 200)
        self.assertEqual(self.req("GET", "/api/state", headers=ok)[0], 200)
        other = {"X-Goog-Authenticated-User-Email": "accounts.google.com:someone@else.com"}
        for method, path in [("GET", "/app/"), ("GET", "/api/state"), ("PUT", "/api/state"), ("POST", "/api/bot/update")]:
            self.assertEqual(self.req(method, path, b"{}", other)[0], 403, path)
        self.assertEqual(serve.iap_email("accounts.google.com:A@B.com"), "a@b.com")


class Pin(ServerCase):
    def test_pin_login(self):
        serve.configure(pin="4321")
        s, body, _ = self.req("GET", "/app/")
        self.assertEqual(s, 200)
        self.assertIn("輸入 PIN", body)
        self.assertEqual(self.req("GET", "/api/state")[0], 401)
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        self.assertIn("PIN 不正確", self.req("POST", "/login", b"pin=0000", form)[1])
        s, _, h = self.req("POST", "/login", b"pin=4321", form)
        self.assertEqual(s, 303)
        cookie = h["Set-Cookie"].split(";")[0]
        self.assertEqual(self.req("GET", "/api/state", headers={"Cookie": cookie})[0], 200)
        self.assertNotIn("Secure", h["Set-Cookie"])
        s, _, h = self.req("POST", "/login", b"pin=4321", dict(form, **{"X-Forwarded-Proto": "https"}))
        self.assertIn("Secure", h["Set-Cookie"])


class OtherSites(ServerCase):
    """Another web site must not be able to use the computer version's server."""

    def test_names_other_than_this_computer_are_refused(self):
        # DNS rebinding: a site's own name pointing at 127.0.0.1 arrives with that name as Host.
        self.assertEqual(self.req("GET", "/api/state", headers={"Host": "evil.example:8765"})[0], 403)
        self.assertEqual(self.req("PUT", "/api/state", {"owned": {}}, {"Host": "evil.example"})[0], 403)
        for host in ("localhost:8765", "127.0.0.1:8765", "[::1]:8765", "192.168.1.20:8765", "my-mac.local:8765"):
            self.assertEqual(self.req("GET", "/api/state", headers={"Host": host})[0], 200, host)

    def test_changes_from_another_origin_are_refused(self):
        host = f"127.0.0.1:{self.port}"
        for origin in ("https://evil.example", "null", "http://localhost:9999"):
            h = {"Host": host, "Origin": origin}
            self.assertEqual(self.req("POST", "/api/quit", b"", h)[0], 403, origin)
            self.assertEqual(self.req("POST", "/api/bot/prices", b"", h)[0], 403, origin)
            self.assertEqual(self.req("PUT", "/api/state", {"owned": {}}, h)[0], 403, origin)
        # The app's own page: same origin as the address it was opened at.
        st = self.req("PUT", "/api/state", {"owned": {"OP01-001": 1}}, {"Host": host, "Origin": f"http://{host}"})
        self.assertEqual(st[0], 200, st[1])

    def test_online_version_keeps_its_own_host_name(self):
        serve.CLOUD = True
        try:
            st = self.req("GET", "/api/auto", headers={"Host": "opcg-xyz.a.run.app"})
            self.assertEqual(st[0], 200)
            h = {"Host": "opcg-xyz.a.run.app", "Origin": "https://evil.example"}
            self.assertEqual(self.req("POST", "/api/bot/prices", b"", h)[0], 403)
            # The app's own page online, with or without a port in Host.
            for host in ("opcg-xyz.a.run.app", "opcg-xyz.a.run.app:443"):
                st = self.req("GET", "/api/state", headers={"Host": host})
                rev = (json.loads(st[1]).get("state") or {}).get("rev") or 0
                st = self.req("PUT", "/api/state", {"owned": {}, "rev": rev},
                              {"Host": host, "Origin": "https://opcg-xyz.a.run.app"})
                self.assertEqual(st[0], 200, (host, st[1]))
        finally:
            serve.CLOUD = False


class OneUpdateAtATime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (serve.DATA, dict(serve.jobs), dict(serve.BOTS))
        serve.DATA = self.tmp.name
        serve.jobs.clear()

    def tearDown(self):
        serve.DATA = self.saved[0]
        serve.jobs.clear(); serve.jobs.update(self.saved[1])
        serve.BOTS.clear(); serve.BOTS.update(self.saved[2])
        self.tmp.cleanup()

    def test_jobs_that_write_data_wait_for_each_other(self):
        serve.jobs["auto-check"] = {"running": True}
        self.assertEqual(serve.run_bot("cards"), "auto-check")
        self.assertEqual(serve.run_bot("update"), "auto-check")
        self.assertEqual(serve.run_bot("auto-check"), "auto-check")
        self.assertNotIn("cards", serve.jobs, "nothing was started")

    def test_a_running_daily_job_counts_too(self):
        with open(os.path.join(self.tmp.name, "auto-update.lock"), "w") as f:
            f.write("1")
        self.assertEqual(serve.run_bot("prices"), "auto-update")

    def test_a_bot_that_cannot_start_is_not_left_running(self):
        serve.BOTS["broken"] = [os.path.join(self.tmp.name, "missing.py")]
        real = serve.subprocess.Popen

        def boom(*a, **kw):
            raise OSError("cannot start")
        serve.subprocess.Popen = boom
        try:
            self.assertIsNone(serve.run_bot("broken"))
            for _ in range(100):
                if not serve.jobs["broken"]["running"]:
                    break
                time.sleep(0.02)
        finally:
            serve.subprocess.Popen = real
        self.assertFalse(serve.jobs["broken"]["running"])
        self.assertEqual(serve.jobs["broken"]["code"], 1)
        self.assertIn("cannot start", serve.jobs["broken"]["log"])


class CloudMode(unittest.TestCase):
    def test_refuses_to_start_without_access_control(self):
        saved = {k: os.environ.pop(k, None) for k in ("ALLOWED_EMAILS", "OPCG_PIN")}
        try:
            self.assertEqual(serve.main(["--cloud"]), 2)
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v
            serve.configure()


class LocalPictures(unittest.TestCase):
    """Computer version: pictures are saved as 400 px WebP when Pillow is installed."""

    def setUp(self):
        self.saved = os.environ.pop("OPCG_IMAGE_WIDTH", None)

    def tearDown(self):
        os.environ.pop("OPCG_IMAGE_WIDTH", None)
        if self.saved is not None:
            os.environ["OPCG_IMAGE_WIDTH"] = self.saved

    def test_default_when_pillow_is_installed(self):
        try:
            import PIL.Image  # noqa: F401
        except ImportError:
            self.assertEqual(serve.local_image_width(), 0)
            self.assertNotIn("OPCG_IMAGE_WIDTH", os.environ)
            return
        self.assertEqual(serve.local_image_width(), 400)
        self.assertEqual(os.environ["OPCG_IMAGE_WIDTH"], "400", "passed on to the bots")

    def test_a_chosen_width_wins(self):
        os.environ["OPCG_IMAGE_WIDTH"] = "0"
        self.assertEqual(serve.local_image_width(), 0, "0 keeps the originals")
        os.environ["OPCG_IMAGE_WIDTH"] = "600"
        self.assertEqual(serve.local_image_width(), 600)


if __name__ == "__main__":
    unittest.main(verbosity=2)
