"""Keep live dashboard secrets in the agent environment from affecting unit tests."""
import os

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
    yield
    server.Handler.admin_password = ""
    server.Handler.guest_password = ""
