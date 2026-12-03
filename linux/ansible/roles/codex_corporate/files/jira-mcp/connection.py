"""Private, on-device first-use settings. MCP stdio never carries credentials."""
import fcntl
import hmac
import os
from pathlib import Path
import secrets
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


def config_path():
    return Path(os.environ.get("JIRA_CONFIG", Path.home() / ".config/jira/credentials"))


def read_settings():
    path = config_path()
    values = {}
    if path.exists():
        if path.stat().st_mode & 0o077:
            raise ValueError(f"Set mode 0600 on {path} before connecting.")
        for line in path.read_text().splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip("\"'")
    for key in ("JIRA_URL", "JIRA_TOKEN", "JIRA_VERIFY", "JIRA_RETRY_429"):
        if key in os.environ:
            values[key] = os.environ[key]
    return values


def validate(values):
    url = urlsplit(values["JIRA_URL"])
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment
            or any(ord(c) < 33 or c == "\\" for c in values["JIRA_URL"])):
        raise ValueError("Enter an HTTPS Jira base URL, optionally with a context path.")
    if not values["JIRA_TOKEN"].strip() or any(
        c in v for v in values.values() for c in ("\r", "\n", "\x00")
    ):
        raise ValueError("Expected nonempty token and single-line settings.")
    verify = values.get("JIRA_VERIFY", "1")
    if verify.lower() not in ("", "1", "true", "yes", "0", "false", "no"):
        ssl.create_default_context(cafile=verify)
    if int(values.get("JIRA_RETRY_429") or 3) < 0:
        raise ValueError("Retry count must be nonnegative.")


def revision():
    try:
        st = config_path().stat()
        return st.st_ino, st.st_mtime_ns, st.st_size
    except FileNotFoundError:
        return None


def save_settings(values, expected_revision, notes=""):
    validate(values)
    path = config_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Concurrent sessions must never overwrite another setup or rotation.
    dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(dir_fd, fcntl.LOCK_EX)
        if revision() != expected_revision:
            raise FileExistsError("Settings changed; reopen setup.")
        if notes and not path.with_name("workflow.md").exists():
            with open(path.with_name("workflow.md"), "x", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
                f.write(notes.rstrip() + "\n")
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            try:
                for key, value in values.items():
                    f.write(f"{key}={value}\n")
                f.flush()
                os.fsync(f.fileno())
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
    finally:
        os.close(dir_fd)


class SetupForm(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # the URL contains a one-use capability

    def reply(self, code, body):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; form-action 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def valid(self):
        return (self.headers.get("Host") == self.server.authority
                and hmac.compare_digest(self.path.encode(), self.server.secret_path.encode()))

    def do_GET(self):
        if not self.valid():
            return self.reply(404, "Not found")
        self.reply(200, """<!doctype html><meta charset=utf-8><title>Connect Jira</title>
<h1>Connect Jira</h1><form method=post autocomplete=off>
<p><label>Jira HTTPS base URL <input required type=url name=url></label></p>
<p><label>Personal access token <input required type=password name=token></label></p>
<p><label>Custom CA bundle path (optional) <input name=ca></label></p>
<p><label>Team drafting conventions (optional, for a new profile) <textarea name=notes></textarea></label></p>
<button>Test connection and save on this computer</button></form>""")

    def do_POST(self):
        origin = self.headers.get("Origin")
        if not self.valid() or (origin and origin != "http://" + self.server.authority):
            return self.reply(403, "Invalid setup request")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 16384:
                return self.reply(400, "Invalid form size")
            fields = parse_qs(self.rfile.read(n).decode(), max_num_fields=4)
            url = fields["url"][0].strip().rstrip("/")
            token = fields["token"][0].strip()
            values = {"JIRA_URL": url, "JIRA_TOKEN": token}
            if fields.get("ca"):
                values["JIRA_VERIFY"] = fields["ca"][0].strip()
            from client import Client
            probe = Client(values)
            try:
                probe.request("GET", "/rest/api/2/myself")
            finally:
                probe.close()
            save_settings(values, self.server.revision, fields.get("notes", [""])[0])
        except FileExistsError:
            return self.reply(409, "Settings changed in another session. Reopen setup.")
        except (ValueError, KeyError, OSError):
            return self.reply(400, "Connection or save failed. Check the URL, PAT, VPN, CA and local file permissions, then retry.")
        self.reply(200, "Settings saved. Return to your Jira task.")
        self.server.shutdown()


_form = None
_lock = threading.Lock()


def setup_url():
    global _form
    if os.environ.get("JIRA_URL") or os.environ.get("JIRA_TOKEN"):
        return "Update the Jira URL and PAT in the server environment and restart the MCP."
    with _lock:
        rev = revision()
        if _form is None or _form[0] != rev:
            server = ThreadingHTTPServer(("127.0.0.1", 0), SetupForm)
            server.revision = rev
            server.authority = f"127.0.0.1:{server.server_port}"
            server.secret_path = "/" + secrets.token_urlsafe(32)
            def serve():
                try:
                    server.serve_forever()
                finally:
                    server.server_close()
            threading.Thread(target=serve, daemon=True).start()
            _form = (rev, "http://" + server.authority + server.secret_path)
        return _form[1]
