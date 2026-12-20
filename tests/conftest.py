"""Shared fixtures."""
from __future__ import annotations

import pytest

from probbot import kejar_cli, service


@pytest.fixture
def no_services(monkeypatch):
    """Nothing here may start, stop or open anything on the machine running the tests
    (they also run as root on the VPS during setup)."""
    calls = {"start": [], "stop": [], "firewall": []}
    monkeypatch.setattr(service, "start", lambda svc, base: calls["start"].append(svc.name) or "systemd")
    monkeypatch.setattr(service, "stop", lambda svc, base, wait=15.0: calls["stop"].append(svc.name) or True)
    monkeypatch.setattr(service, "active", lambda svc, base: False)
    monkeypatch.setattr(service, "restart_if_active", lambda svc, base: False)
    monkeypatch.setattr(kejar_cli, "open_firewall", lambda port: calls["firewall"].append(port) or "tes")
    monkeypatch.setattr(kejar_cli, "local_ip", lambda: "203.0.113.9")
    return calls
