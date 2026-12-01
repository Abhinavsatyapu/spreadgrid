"""Admin / guest HTTP Basic roles for the dashboard (auth layer only)."""
from __future__ import annotations

import base64
import json
import threading
import urllib.error
import urllib.request

import pytest

from spreadgrid.dashboard import server


ADMIN_PW = "test-admin-pw"
GUEST_PW = "test-guest-pw"


def _srv(tmp_path):
    srv = server.serve([str(tmp_path / "none.db")], 0, str(tmp_path), "127.0.0.1",
                       admin_password=ADMIN_PW, guest_password=GUEST_PW)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _req(url, user=None, password=None, method="GET", data=None, headers=None):
    h = dict(headers or {})
    if user is not None:
        token = base64.b64encode(f"{user}:{password or ''}".encode()).decode()
        h["Authorization"] = "Basic " + token
    return urllib.request.Request(url, data=data, headers=h, method=method)


def _code(opener, req):
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


@pytest.fixture
def dash(tmp_path):
    srv, base = _srv(tmp_path)
    try:
        yield base, _opener()
    finally:
        srv.shutdown()
        server.Handler.admin_password = ""
        server.Handler.guest_password = ""


def test_admin_can_read_pages(dash):
    base, op = dash
    for path in ("/grid", "/statarb", "/api/me", "/api/grid-config"):
        code, body = _code(op, _req(base + path, "admin", ADMIN_PW))
        assert code == 200, path
        if path == "/api/me":
            assert json.loads(body) == {"user": "admin", "role": "admin", "readonly": False}


def test_guest_can_read_but_cannot_mutate(dash):
    base, op = dash
    for path in ("/grid", "/statarb", "/api/me", "/api/grid-live", "/api/statarb"):
        code, body = _code(op, _req(base + path, "guest", GUEST_PW))
        assert code == 200, path
        if path in ("/grid", "/statarb"):
            assert b"window.SG_ROLE=\"guest\"" in body or b"window.SG_ROLE='guest'" in body or b'sg-guest' in body
        if path == "/api/me":
            assert json.loads(body) == {"user": "guest", "role": "guest", "readonly": True}
    # mutating endpoints
    hdr = {"Content-Type": "application/json", "X-SG-Edit": "1"}
    payload = json.dumps({"ticker": "MU"}).encode()
    for path, method in (
        ("/api/grid-config", "POST"),
        ("/api/statarb-cmd", "POST"),
        ("/api/kill", "POST"),
        ("/api/unkill", "POST"),
        ("/api/reset", "POST"),
        ("/api/grid-config", "PUT"),
        ("/api/grid-config", "DELETE"),
    ):
        code, body = _code(op, _req(base + path, "guest", GUEST_PW, method=method, data=payload, headers=hdr))
        assert code == 403, (path, method, code, body[:200])


def test_old_credentials_and_missing_auth_are_401(dash, monkeypatch):
    base, op = dash
    # Retired login and leftover DASH_* env must not authenticate.
    monkeypatch.setenv("DASH_USER", "abhinav")
    monkeypatch.setenv("DASH_PASSWORD", "retired-legacy-password")
    cases = [
        _req(base + "/grid"),
        _req(base + "/statarb"),
        _req(base + "/grid", "abhinav", "retired-legacy-password"),
        _req(base + "/grid", "admin", "retired-legacy-password"),
        _req(base + "/grid", "guest", "retired-legacy-password"),
        _req(base + "/grid", "admin", ""),
        _req(base + "/api/kill", "abhinav", "retired-legacy-password", method="POST",
             data=b"{}", headers={"Content-Type": "application/json", "X-SG-Edit": "1"}),
    ]
    for req in cases:
        code, _ = _code(op, req)
        assert code == 401, req.full_url


def test_healthz_is_open(dash):
    base, op = dash
    code, body = _code(op, _req(base + "/healthz"))
    assert code == 200 and json.loads(body)["ok"] is True
    code, body = _code(op, _req(base + "/healthz?probe=1"))
    assert code == 200 and json.loads(body)["ok"] is True
    code, body = _code(op, _req(base + "/healthz", method="HEAD"))
    assert code == 200


def test_legacy_env_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("DASH_USER", "abhinav")
    monkeypatch.setenv("DASH_PASSWORD", "retired-legacy-password")
    srv = server.serve([str(tmp_path / "n.db")], 0, str(tmp_path), "127.0.0.1",
                       admin_password="pw", guest_password="gw")
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        op = _opener()
        code, _ = _code(op, _req(base + "/grid", "abhinav", "retired-legacy-password"))
        assert code == 401
        code, _ = _code(op, _req(base + "/grid", "admin", "pw"))
        assert code == 200
    finally:
        srv.shutdown()


def test_hash_only_admin_and_guest(tmp_path):
    from spreadgrid.dashboard import server as S
    admin_h = S.hash_password(ADMIN_PW, iterations=100_000)
    guest_h = S.hash_password(GUEST_PW, iterations=100_000)
    srv = S.serve([str(tmp_path / "none.db")], 0, str(tmp_path), "127.0.0.1",
                  admin_password="", guest_password="", admin_hash=admin_h, guest_hash=guest_h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        op = _opener()
        code, _ = _code(op, _req(base + "/grid", "admin", ADMIN_PW))
        assert code == 200
        code, _ = _code(op, _req(base + "/statarb", "guest", GUEST_PW))
        assert code == 200
        hdr = {"Content-Type": "application/json", "X-SG-Edit": "1"}
        code, _ = _code(op, _req(base + "/api/grid-config", "guest", GUEST_PW, method="POST",
                                 data=b"{}", headers=hdr))
        assert code == 403
        code, _ = _code(op, _req(base + "/grid", "admin", "wrong-password"))
        assert code == 401
        code, _ = _code(op, _req(base + "/grid"))
        assert code == 401
    finally:
        srv.shutdown()
        S.Handler.admin_pw_hash = ""
        S.Handler.guest_pw_hash = ""


def test_public_bind_without_secrets_fails_closed_not_crash(tmp_path):
    from spreadgrid.dashboard import server as S
    srv = S.serve([str(tmp_path / "none.db")], 0, str(tmp_path), "0.0.0.0",
                  admin_password="", guest_password="")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        op = _opener()
        code, _ = _code(op, _req(base + "/healthz"))
        assert code == 200
        code, _ = _code(op, _req(base + "/grid"))
        assert code == 401
        code, _ = _code(op, _req(base + "/grid", "admin", "x"))
        assert code == 401
    finally:
        srv.shutdown()
        S.Handler.require_auth = False
