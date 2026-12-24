"""Private Nginx auth_request adapter for Atlas. No browser receives a Hub token."""

import hashlib
import http.client
import http.server
import json
import os
from pathlib import Path
import socket
import socketserver
import signal
import sys
import time
from urllib.parse import urlsplit

import jwt
from cryptography.hazmat.primitives.serialization import load_pem_public_key

SESSION = "__Host-site-session"
GOOGLE = "__Host-agbot-google-staging"


def cookie(raw, name):
    found = [v.strip() for v in raw.split(";") if v.strip().startswith(name + "=")]
    if len(found) != 1 or found[0] == name + "=":
        raise ValueError("missing or ambiguous cookie")
    return found[0]


def binding(token, key, cfg, email):
    claims = jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        audience=cfg["audience"],
        issuer=cfg["origin"],
        options={
            "require": ["iss", "sub", "aud", "role", "amr", "iat", "exp", "auth_time"]
        },
    )
    account = cfg["accounts"].get(claims["sub"])
    if (
        not account
        or claims["aud"] != cfg["audience"]
        or claims["iss"] != cfg["origin"]
        or account["email"] != email
        or account["role"] != claims["role"]
        or claims["amr"] != ["mfa", "webauthn"]
        or any(type(claims[k]) != int for k in ("iat", "exp", "auth_time"))
        or claims["exp"] - claims["iat"] != 45
        or not claims["iat"] - 28800 <= claims["auth_time"] <= claims["iat"] + 1
    ):
        raise ValueError("unbound identity")
    return account


def call(endpoint, path, headers, data=None):
    connection = http.client.HTTPConnection(
        "127.0.0.1", endpoint if isinstance(endpoint, int) else 80, timeout=5
    )
    try:
        if isinstance(endpoint, str):
            connection.sock = socket.socket(socket.AF_UNIX)
            connection.sock.settimeout(5)
            connection.sock.connect(endpoint)
        body = None if data is None else json.dumps(data)
        connection.request(
            "POST" if body else "GET",
            path,
            body,
            {"Content-Type": "application/json", **headers},
        )
        res = connection.getresponse()
        return res.status, res.headers, res.read(65536)
    finally:
        connection.close()


class Broker:
    def __init__(self, root):
        self.cfg = json.loads((root / "bindings.json").read_text())
        self.key = load_pem_public_key((root / "issuer.pem").read_bytes())
        self.host = urlsplit(self.cfg["origin"]).netloc
        self.sessions = {}

    def revoke(self, token):
        status, _, _ = call(
            self.cfg["hub_port"],
            "/api/portal/logout",
            {"Authorization": "Bearer " + token},
            {},
        )
        if status not in (200, 204, 401):
            raise OSError("Hub unavailable")

    def expire(self, closing=False):
        now = time.monotonic()
        for digest, (token, seen, _) in list(self.sessions.items()):
            if closing or now - seen >= 900:
                try:
                    self.revoke(token)
                except (OSError, http.client.HTTPException):
                    continue
                del self.sessions[digest]

    def authorize(self, headers, logout):
        cfg = self.cfg
        origin = headers.get_all("Origin", [])
        if (
            logout or headers.get("X-Original-Method") not in ("GET", "HEAD")
        ) and origin != [cfg["origin"]]:
            return 403, None
        raw = ";".join(headers.get_all("Cookie", []))
        try:
            session = cookie(raw, SESSION)
        except ValueError:
            return (200 if logout else 401), None
        digest = hashlib.sha256(session.encode()).digest()
        private = {"Cookie": session, "Host": self.host}
        if logout:
            status, _, _ = call(
                cfg["gateway"],
                "/_passkey/logout",
                {**private, "Origin": cfg["origin"]},
                {},
            )
            if status != 200:
                return 503, None
            if digest in self.sessions:
                self.revoke(self.sessions[digest][0])
                del self.sessions[digest]
            return 200, None
        try:
            google = cookie(raw, GOOGLE)
        except ValueError:
            return 401, None
        status, proof, _ = call(
            cfg["google_port"],
            "/oauth2/auth",
            {"Cookie": google, "Host": self.host, "X-Forwarded-Proto": "https"},
        )
        if status != 202:
            return 401, None
        status, assertion, _ = call(cfg["gateway"], "/verify", private)
        if status != 204:
            return 401, None
        account = binding(
            assertion["X-Site-Identity"], self.key, cfg, proof["X-Auth-Request-Email"]
        )
        now = time.monotonic()
        if digest in self.sessions:
            token, _, subject = self.sessions[digest]
            if subject != account["account_id"]:
                return 403, None
        else:
            if len(self.sessions) >= 128:
                return 503, None
            status, _, body = call(
                cfg["hub_port"],
                "/api/portal/login",
                {},
                {"access_code": account["code"]},
            )
            if status != 200:
                return 503, None
            identity = json.loads(body)
            token = identity["token"]
            if any(identity[k] != account[k] for k in ("account_id", "org_id")):
                self.revoke(token)
                return 403, None
        self.sessions[digest] = (token, now, account["account_id"])
        return 204, token


class Server(socketserver.UnixStreamServer):
    request_queue_size = 128

    def service_actions(self):
        self.broker.expire()


class Handler(http.server.BaseHTTPRequestHandler):
    timeout = 6

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.reply(False)

    def do_POST(self):
        self.reply(True)

    def reply(self, logout):
        token = None
        try:
            if self.path != ("/logout" if logout else "/verify"):
                status = 404
            else:
                status, token = self.server.broker.authorize(self.headers, logout)
        except (jwt.InvalidTokenError, ValueError):
            status = 403
        except (OSError, KeyError, TypeError, http.client.HTTPException):
            status = 503
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        if token:
            self.send_header("X-Atlas-Authorization", "Bearer " + token)
        if logout and status == 200:
            for name in (GOOGLE, SESSION, "__Host-site-flow"):
                self.send_header(
                    "Set-Cookie",
                    name + "=; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=Lax",
                )
            self.send_header("Content-Type", "application/json")
        self.end_headers()
        if logout and status == 200:
            self.wfile.write(b"{}")


if __name__ == "__main__":
    root, path = sys.argv[1:]
    os.umask(0o007)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with Server(path, Handler) as server:
        server.broker = Broker(Path(root))
        try:
            server.serve_forever()
        finally:
            server.broker.expire(closing=True)
