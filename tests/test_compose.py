"""Reads a real compose file through `docker compose config`; skipped without Docker Compose."""
import shutil
import subprocess
from pathlib import Path

import pytest

import devmenu

FIXTURE = Path(__file__).parent / "fixtures/shop"

pytestmark = pytest.mark.skipif(
    not shutil.which("docker") or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode,
    reason="needs docker compose")


def test_inspect_fixture(monkeypatch):
    monkeypatch.setattr(devmenu, "refresh_state", lambda p: None)     # no daemon calls for containers
    p = devmenu.inspect(devmenu.Project("shop", FIXTURE, FIXTURE / "deploy/local/docker-compose.yml"))
    assert p.error == ""
    assert p.compose_name == "devmenu-test-shop"
    assert p.services == ["web"] and sorted(p.bot_services) == ["bot", "bot2"]
    assert p.ports == [18765, 18766, 18767]
    assert [(link.title, link.url) for link in p.links] == [
        ("Site", "http://localhost:18765/"), ("Admin (staff only)", "http://localhost:18765/admin/")]
    # bot2 repeats the path /hook, so only the first bot is kept, with a warning
    assert [(w.service, w.path, w.port, w.token) for w in p.webhooks] == [("bot", "/hook", 18766, "123:abc")]
    assert len(p.warnings) == 1 and "already used" in p.warnings[0]
