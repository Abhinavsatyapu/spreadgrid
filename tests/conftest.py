"""Keep live dashboard secrets in the agent environment from affecting unit tests."""
import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_dash_auth(monkeypatch):
    for key in (
        "SG_ADMIN_PASSWORD",
        "SG_GUEST_PASSWORD",
        "DASH_PASSWORD",
        "DASH_USER",
        "DASH_ADMIN_PASSWORD",
        "DASH_GUEST_PASSWORD",
        "SG_ADMIN_PW_HASH",
        "SG_GUEST_PW_HASH",
    ):
        monkeypatch.delenv(key, raising=False)
    # Import lazily so collecting other tests does not require the package path first.
    try:
        from spreadgrid.dashboard import server
    except Exception:
        yield
        return
    server.Handler.admin_password = ""
    server.Handler.guest_password = ""
    server.Handler.admin_pw_hash = ""
    server.Handler.guest_pw_hash = ""
    server.Handler.require_auth = False
    monkeypatch.setattr(server, "AUTH_HASH_PATH", Path("/tmp/spreadgrid-no-dash-auth.json"))
    yield
    server.Handler.admin_password = ""
    server.Handler.guest_password = ""
    server.Handler.admin_pw_hash = ""
    server.Handler.guest_pw_hash = ""
    server.Handler.require_auth = False
