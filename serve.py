#!/usr/bin/env python3
"""Server for the OPCG collection app.

    python3 serve.py                    # this computer only: http://localhost:8765
    python3 serve.py --port 9000
    python3 serve.py --lan --pin 4321   # also from a phone on the same Wi-Fi
    python3 serve.py --cloud            # online (Cloud Run): see deploy/README.md

* Serves the app (app/) and the bot output (data/).
* Saves the collection to data/collection.json (with a dated backup per day).
* Lets the app's Settings page run the bots, and (computer version) runs the
  automatic updates chosen in Settings every 30 minutes while it is open.

Settings from the environment (used by --cloud):
    OPCG_DATA        folder for data (default: ./data). On Cloud Run: a mounted
                     Cloud Storage bucket, e.g. /data.
    ALLOWED_EMAILS   comma list of Google accounts allowed in. Checked against the
                     header Identity-Aware Proxy (IAP) adds to every request.
    OPCG_PIN         PIN asked on first visit (same as --pin).
    PORT             port to listen on (Cloud Run sets it).

Standard library only.
"""
import argparse
import hmac
import ipaddress
import json
import mimetypes
import os
import posixpath
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

mimetypes.add_type("image/webp", ".webp")  # older Pythons do not know it; compressed card pictures use it

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.abspath(os.environ.get("OPCG_DATA") or os.path.join(ROOT, "data"))
STATE = os.path.join(DATA, "collection.json")
BOTS = {
    "cards": [os.path.join(ROOT, "bot", "scrape_cards.py")],
    "cards-images": [os.path.join(ROOT, "bot", "scrape_cards.py"), "--images"],
    "update": [os.path.join(ROOT, "bot", "scrape_cards.py"), "--images"],  # new series, new cards, new/changed images
    "decks": [os.path.join(ROOT, "bot", "scrape_decks.py")],
    "prices": [os.path.join(ROOT, "bot", "scrape_prices.py")],
    "products": [os.path.join(ROOT, "bot", "scrape_products.py")],  # release dates of new series
    "auto": [os.path.join(ROOT, "bot", "auto_update.py"), "--force"],     # 「立即執行一次」
    "auto-check": [os.path.join(ROOT, "bot", "auto_update.py")],          # scheduled check: runs only what is due
    # Computer version only (left out online): check GitHub for a newer program, and update to it.
    "app-check": [os.path.join(ROOT, "bot", "self_update.py"), "--check"],
    "app-update": [os.path.join(ROOT, "bot", "self_update.py")],
}
LOCAL_ONLY_BOTS = ("app-check", "app-update")
# Jobs that write the data folder. Only one of them runs at a time, so two bots never write the
# same files together (for example 「下載卡表」 while the half-hourly automatic update reads cards).
DATA_WRITERS = ("cards", "cards-images", "update", "decks", "prices", "products", "auto", "auto-check")
AUTO_LOCK_STALE = 4 * 3600  # same as bot/auto_update.py


def drop_local_only_bots():
    """Online version: no program update from the app (it is updated by deploys)."""
    for name in LOCAL_ONLY_BOTS:
        BOTS.pop(name, None)
AUTO_CHECK_EVERY = 30 * 60  # seconds, computer version only (online: Cloud Scheduler)
# Files under data/ the browser may load. Everything else there (collection.json,
# backups, raw pages, the PIN) is only reachable through the API.
PUBLIC_DATA = {"cards.js", "cards.json", "decks.js", "decks.json", "prices.js", "prices.json", "products.js", "products.json"}
IAP_EMAIL_HEADER = "X-Goog-Authenticated-User-Email"

PIN = None             # set by --pin / OPCG_PIN
ALLOWED_EMAILS = set()  # set from ALLOWED_EMAILS
CLOUD = False          # set by --cloud

LOGIN = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>OPCG 卡庫</title><body style="font:16px system-ui;display:grid;place-items:center;min-height:90vh;margin:0">
<form method="post" action="/login"><p>輸入 PIN</p><input name="pin" type="password" inputmode="numeric" autofocus
style="font-size:20px;padding:8px"> <button style="font-size:18px;padding:8px 14px">進入</button>%s</form></body>"""

state_lock = threading.Lock()
jobs = {}  # name -> {"running", "log", "code", "started"}
lock = threading.Lock()


def auto_update_running():
    """True while bot/auto_update.py holds its lock: the online daily job, or an update started
    outside this server."""
    path = os.path.join(DATA, "auto-update.lock")
    try:
        return time.time() - os.path.getmtime(path) < AUTO_LOCK_STALE
    except OSError:
        return False


def busy_with(name):
    """The job that stops `name` from starting now, or None. Call with `lock` held."""
    if jobs.get(name, {}).get("running"):
        return name
    if name in DATA_WRITERS:
        for other in DATA_WRITERS:
            if jobs.get(other, {}).get("running"):
                return other
        if auto_update_running():
            return "auto-update"
    return None


def run_bot(name):
    """Start a bot. Returns None when it started, else the name of the job that is in the way."""
    with lock:
        other = busy_with(name)
        if other:
            return other
        jobs[name] = {"running": True, "log": "", "code": None, "started": time.time()}

    def work():
        code = 1
        try:
            env = dict(os.environ, OPCG_DATA=DATA)
            proc = subprocess.Popen([sys.executable, "-u", "-I"] + BOTS[name], cwd=ROOT, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    encoding="utf-8", errors="replace")
            for line in proc.stdout:
                with lock:
                    jobs[name]["log"] = (jobs[name]["log"] + line)[-20000:]
            code = proc.wait()
        except Exception as e:  # could not start: record it, and never leave the job marked as running
            with lock:
                jobs[name]["log"] += f"\nError: {e}\n"
        finally:
            with lock:
                jobs[name].update(running=False, code=code)

    threading.Thread(target=work, daemon=True).start()
    return None


def auto_check_loop():
    """Computer version: while the app is open, run the updates that are due."""
    time.sleep(120)
    while True:
        run_bot("auto-check")  # does nothing while another update is running
        time.sleep(AUTO_CHECK_EVERY)


def iap_email(header_value):
    """'accounts.google.com:me@example.com' -> 'me@example.com'."""
    v = (header_value or "").strip()
    return v.split(":", 1)[1].lower() if ":" in v else v.lower()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def log_message(self, fmt, *args):  # quieter console
        if args and "/api/" in str(args[0]):
            return
        super().log_message(fmt, *args)

    # ---------------------------------------------------------- files
    def _route(self):
        """'app' / 'data' / None for the request path, plus the safe relative part."""
        path = posixpath.normpath(unquote(urlsplit(self.path).path))
        parts = [p for p in path.split("/") if p]
        if not parts or ".." in parts:
            return None, ""
        if parts[0] == "app":
            return "app", "/".join(parts[1:])
        if parts[0] == "data":
            rest = parts[1:]
            if len(rest) == 1 and rest[0] in PUBLIC_DATA:
                return "data", rest[0]
            if len(rest) == 2 and rest[0] == "images" and rest[1] != "manifest.json":
                return "data", "/".join(rest)
        return None, ""

    def translate_path(self, path):
        area, rel = self._route()
        if area == "app":
            return os.path.join(ROOT, "app", *rel.split("/")) if rel else os.path.join(ROOT, "app") + os.sep
        if area == "data":
            return os.path.join(DATA, *rel.split("/"))
        return os.path.join(ROOT, "__not_served__")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self):
        if self.path.startswith("/data/") and not self.path.startswith("/data/images/"):
            self.send_header("Cache-Control", "no-store")
        elif self.path.startswith("/data/images/"):
            # Card pictures rarely change: let the browser keep them for a week, so each picture
            # crosses the network once instead of on every visit (online data transfer is billed).
            self.send_header("Cache-Control", "private, max-age=604800")
        elif self.path.startswith("/app/"):
            # The program itself: ask the server each time whether it changed (a quick 304 when it
            # has not), so a new version shows on the next reload instead of a copy kept in the browser.
            self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    # ----------------------------------------------------------- auth
    def _host_ok(self):
        """Computer version: only answer requests addressed to this computer by an IP address or
        'localhost'. A web page under another name that points at 127.0.0.1 (DNS rebinding) is
        refused. The online version sits behind Cloud Run and IAP / the PIN instead."""
        if CLOUD:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        if host.startswith("["):  # [::1]:8765
            host = host[1:].split("]", 1)[0]
        elif host.count(":") == 1:
            host = host.split(":", 1)[0]
        if host == "localhost" or host.endswith(".local"):  # .local: the Mac's name on home Wi-Fi (Bonjour)
            return True
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False

    def _origin_ok(self):
        """A change (POST / PUT) must come from the app's own pages: a browser adds Origin to such
        requests, so another web site cannot stop the server, start bots or replace the collection.
        Requests without Origin (curl, the Mac launcher) are allowed."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        got = urlsplit(origin.strip().lower())
        if not CLOUD:
            host = (self.headers.get("Host") or "").strip().lower()
            return got.netloc == host != ""
        # Online: Cloud Run / a proxy may add or drop the :443 port, or pass the name the browser
        # used in X-Forwarded-Host, so compare names only.
        names = {(self.headers.get(h) or "").strip().lower().rsplit(":", 1)[0]
                 for h in ("Host", "X-Forwarded-Host")}
        return bool(got.hostname) and got.hostname in names

    def _foreign(self, change=False):
        """True when the request was refused for coming from somewhere else."""
        if not self._host_ok() or (change and not self._origin_ok()):
            self.send_error(403, "Refused: not from the OPCG app")
            return True
        return False

    def _email_ok(self):
        if not ALLOWED_EMAILS:
            return True
        return iap_email(self.headers.get(IAP_EMAIL_HEADER)) in ALLOWED_EMAILS

    def _pin_ok(self):
        if not PIN:
            return True
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "opcg_pin" and hmac.compare_digest(v, PIN):
                return True
        return False

    def _deny(self):
        """False when the request may go on; otherwise the refusal has been sent."""
        if not self._email_ok():
            self.send_error(403, "This Google account is not allowed")
            return True
        if not self._pin_ok():
            self._login_page()
            return True
        return False

    def _login_page(self, msg=""):
        body = (LOGIN % msg).encode("utf-8")
        self.send_response(401 if self.path.startswith("/api/") else 200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # -------------------------------------------------------- methods
    def do_HEAD(self):
        if self._foreign() or self._deny():
            return
        if self._route()[0] is None:
            return self.send_error(404)
        return super().do_HEAD()

    def do_GET(self):
        if self._foreign() or self._deny():
            return
        if self.path in ("/", "/index.html"):
            self.send_response(302)
            self.send_header("Location", "/app/")
            self.end_headers()
            return
        if self.path == "/api/state":
            if os.path.exists(STATE):
                with open(STATE, encoding="utf-8") as f:
                    return self._json({"ok": True, "state": json.load(f)})
            return self._json({"ok": True, "state": None})
        if self.path == "/api/bot":
            with lock:
                return self._json({"ok": True, "jobs": jobs})
        if self.path == "/api/auto":
            try:
                with open(os.path.join(DATA, "auto-update.json"), encoding="utf-8") as f:
                    status = json.load(f)
            except (OSError, ValueError):
                status = {}
            return self._json({"ok": True, "cloud": CLOUD, "status": status})
        if self._route()[0] is None:
            return self.send_error(404)
        return super().do_GET()

    def do_PUT(self):
        if self._foreign(change=True) or self._deny():
            return
        if self.path != "/api/state":
            return self.send_error(404)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            state = json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return self._json({"ok": False, "error": "bad json"}, 400)
        with state_lock:
            return self._save_state(state)

    def _save_state(self, state):
        current = None
        if os.path.exists(STATE):
            with open(STATE, encoding="utf-8") as f:
                current = json.load(f)
        cur_rev = (current or {}).get("rev") or 0
        if current is not None and (state.get("rev") or 0) != cur_rev:
            # Another device saved first: send its copy back instead of overwriting it.
            return self._json({"ok": False, "conflict": True, "state": current}, 409)
        state["rev"] = cur_rev + 1
        os.makedirs(DATA, exist_ok=True)
        backup = os.path.join(DATA, "backups", time.strftime("collection-%Y-%m-%d.json"))
        if os.path.exists(STATE) and not os.path.exists(backup):
            os.makedirs(os.path.dirname(backup), exist_ok=True)
            shutil.copyfile(STATE, backup)
        tmp = STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE)
        return self._json({"ok": True, "rev": state["rev"]})

    def do_POST(self):
        if self._foreign(change=True):
            return None
        if self.path == "/login" and PIN:
            if not self._email_ok():
                return self.send_error(403, "This Google account is not allowed")
            n = int(self.headers.get("Content-Length") or 0)
            pin = (parse_qs(self.rfile.read(n).decode("utf-8")).get("pin") or [""])[0]
            if not hmac.compare_digest(pin, PIN):
                time.sleep(1)
                return self._login_page("<p style='color:#c0392b'>PIN 不正確</p>")
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            self.send_response(303)
            self.send_header("Set-Cookie", f"opcg_pin={PIN}; Path=/; Max-Age=31536000; SameSite=Strict; HttpOnly{secure}")
            self.send_header("Location", "/app/")
            self.end_headers()
            return None
        if self._deny():
            return
        if self.path == "/api/quit" and not CLOUD:
            # Computer version: 「關閉程式」 stops this server (the Mac app leaves it running in the background).
            self._json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return None
        if self.path.startswith("/api/bot/"):
            name = self.path.rsplit("/", 1)[1]
            if name not in BOTS:
                return self.send_error(404)
            busy = run_bot(name)
            # started: False with busy = the job in the way (the same name when it is already running).
            return self._json({"ok": True, "started": busy is None, "busy": busy})
        return self.send_error(404)


def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 80))  # no packet is sent; picks the LAN interface
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


def configure(pin=None, emails=None):
    global PIN, ALLOWED_EMAILS
    PIN = pin or None
    ALLOWED_EMAILS = {e.strip().lower() for e in (emails or "").split(",") if e.strip()}


def local_image_width():
    """Computer version: pictures are saved as 400 px WebP (about a fifth of the size: 1.1 GB of
    originals becomes about 0.2 GB) when Pillow is installed. OPCG_IMAGE_WIDTH, when set, wins
    (0 keeps the originals). Returns the width the bots will use, 0 for originals."""
    if "OPCG_IMAGE_WIDTH" not in os.environ:
        try:
            import PIL.Image  # noqa: F401
        except ImportError:
            return 0
        os.environ["OPCG_IMAGE_WIDTH"] = "400"
    try:
        return max(0, int(os.environ["OPCG_IMAGE_WIDTH"] or 0))
    except ValueError:
        return 0


def main(argv=None):
    global CLOUD
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, help="port (default 8765, or $PORT with --cloud)")
    ap.add_argument("--lan", action="store_true", help="also listen on your home network (for your phone)")
    ap.add_argument("--pin", help="PIN asked on first visit (strongly advised with --lan)")
    ap.add_argument("--cloud", action="store_true",
                    help="online mode: listen on all interfaces at $PORT; needs ALLOWED_EMAILS or a PIN")
    args = ap.parse_args(argv)
    configure(args.pin or os.environ.get("OPCG_PIN"), os.environ.get("ALLOWED_EMAILS"))
    if args.cloud and not (ALLOWED_EMAILS or PIN):
        print("Refusing to start: --cloud needs ALLOWED_EMAILS (with IAP) or OPCG_PIN, "
              "otherwise anyone with the address could open your collection.", file=sys.stderr)
        return 2
    CLOUD = bool(args.cloud)
    if CLOUD:
        drop_local_only_bots()
    port = args.port or (int(os.environ.get("PORT", "8080")) if args.cloud else 8765)
    host = "0.0.0.0" if (args.lan or args.cloud) else "127.0.0.1"
    os.makedirs(DATA, exist_ok=True)
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"OPCG app: http://localhost:{port}   data: {DATA}   (Ctrl+C to stop)")
    if ALLOWED_EMAILS:
        print("  allowed Google accounts: " + ", ".join(sorted(ALLOWED_EMAILS)))
    if not CLOUD:
        width = local_image_width()
        print(f"  card pictures: {width} px WebP" if width else
              "  card pictures: originals (install Pillow to save them about five times smaller)")
        threading.Thread(target=auto_check_loop, daemon=True).start()
    if args.lan:
        for ip in lan_ips():
            print(f"  phone (same Wi-Fi): http://{ip}:{port}")
        if not PIN:
            print("  ! no --pin: anyone on this Wi-Fi can open and change your collection")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
