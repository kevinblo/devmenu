import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import devmenu
from devmenu import Config, Link, Project, Webhook

# ---------------------------------------------------------------- config / discovery

def write_config(tmp_path, monkeypatch, text: str) -> None:
    path = tmp_path / "config.yml"
    path.write_text(text)
    monkeypatch.setattr(devmenu, "CONFIG", path)


def test_config_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(devmenu, "CONFIG", tmp_path / "none.yml")
    cfg = devmenu.load_config()
    assert cfg.projects_dir == Path.home() / "projects"
    assert cfg.compose_path == devmenu.DEFAULT_COMPOSE
    assert cfg.projects is None and cfg.shared_compose is None and cfg.tunnel_hostname is None


def test_config_values(tmp_path, monkeypatch):
    write_config(tmp_path, monkeypatch, """
lang: ru
projects_dir: ~/code
shared: {compose: ~/infra.yml, containers: [postgres]}
tunnel: {hostname: Bots.Example.com, token_file: ~/t}
""")
    cfg = devmenu.load_config()
    assert cfg.lang == "ru"
    assert cfg.projects_dir == Path.home() / "code"
    assert cfg.shared_compose == Path.home() / "infra.yml" and cfg.shared_containers == ["postgres"]
    assert cfg.tunnel_hostname == "bots.example.com"
    assert cfg.tunnel_token_file == Path.home() / "t"


@pytest.mark.parametrize("text", ["projects_dir: [unclosed", "tunnel: {hostname: 'evil\"\\n  x: y'}"])
def test_config_errors_exit(tmp_path, monkeypatch, text):
    write_config(tmp_path, monkeypatch, text)
    with pytest.raises(SystemExit):
        devmenu.load_config()


def test_discover(tmp_path):
    compose = "deploy/local/docker-compose.yml"
    for rel in ("shop", "blog/blog-backend", "a/b/c/too-deep", "empty"):
        d = tmp_path / rel
        d.mkdir(parents=True)
        if rel != "empty":
            (d / "deploy/local").mkdir(parents=True)
            (d / compose).write_text("services: {}\n")
    (tmp_path / "shop/admin/deploy/local").mkdir(parents=True)        # a second stack inside shop
    (tmp_path / "shop/admin" / compose).write_text("services: {}\n")
    found = {p.name: p.root for p in devmenu.discover(Config(tmp_path, compose, None, None, []))}
    assert found == {"shop": tmp_path / "shop", "blog": tmp_path / "blog/blog-backend",
                     "shop/admin": tmp_path / "shop/admin"}


def test_discover_missing_dir(tmp_path):
    assert devmenu.discover(Config(tmp_path / "nope", devmenu.DEFAULT_COMPOSE, None, None, [])) == []


# ---------------------------------------------------------------- labels

SVC = {"ports": [{"published": "18001"}], "environment": {"TOK": "123:abc", "SEC": "good_secret-1", "BAD": "no spaces!"}}


def test_parse_webhook():
    w, warning = devmenu.parse_webhook("bot", SVC, " /hook/x.php | TOK | SEC ")
    assert warning == ""
    assert (w.service, w.path, w.token_var, w.port, w.token, w.secret) == \
        ("bot", "/hook/x.php", "TOK", 18001, "123:abc", "good_secret-1")


def test_parse_webhook_bad_secret_falls_back_to_random():
    w, warning = devmenu.parse_webhook("bot", SVC, "/hook|TOK|BAD")
    assert w.secret == "" and "random secret" in warning


@pytest.mark.parametrize("label, svc", [
    ("hook|TOK", SVC),                          # path without a slash
    ("/hook;return 200|TOK", SVC),              # would inject into the nginx config
    ("/hook", SVC),                             # no token variable
    ("/hook|TOK", {"environment": {}}),         # no published port
])
def test_parse_webhook_rejects(label, svc):
    w, warning = devmenu.parse_webhook("bot", svc, label)
    assert w is None and warning


@pytest.mark.parametrize("titles, expected", [
    (["Back-office", "Back-office full (SaaS, all modules)"], ["Back-office", "Back-office full"]),
    (["Back-office full (SaaS, all modules)", "Back-office"], ["Back-office full", "Back-office"]),
    (["Status BFF → API gateway", "API"], ["Status", "API"]),
    (["Site (public)"], ["Site"]),
])
def test_short_titles(titles, expected):
    assert devmenu.short_titles([Link(str(i), t, "u") for i, t in enumerate(titles)]) == expected


# ---------------------------------------------------------------- docker ps status

@pytest.mark.parametrize("status, expected", [
    ("Up 3 hours (healthy)", (10800, "healthy")),
    ("Up About an hour", (3600, "")),
    ("Up Less than a second", (0, "")),
    ("Up 5 minutes (health: starting)", (300, "starting")),
    ("Up 2 days (unhealthy)", (172800, "unhealthy")),
    ("Up About a minute (Paused)", (60, "")),
    ("Exited (0) 2 hours ago", (None, "")),
])
def test_parse_status(status, expected):
    assert devmenu.parse_status(status) == expected


@pytest.mark.parametrize("seconds, text", [(0, "0s"), (59, "59s"), (60, "1m"), (7200, "2h"), (90000, "1d")])
def test_short_duration(seconds, text):
    assert devmenu.short_duration(seconds) == text


def test_state():
    p = Project("x", Path("/x"), Path("/x/c.yml"), services=["web", "db"], bot_services=["bot"])
    assert p.state == "down"
    p.running = {"web"}
    assert p.state == "partial"
    p.running = {"web", "db"}
    assert p.state == "up"
    p.running, p.exited = {"bot"}, {"web"}
    assert p.state == "partial"
    p.error = "missing"
    assert p.state == "missing"


# ---------------------------------------------------------------- tunnel

def test_nginx_conf_has_one_location_per_bot():
    conf = devmenu.nginx_conf([(Webhook("a", "/one", "T", 18001), "s1"), (Webhook("b", "/two", "T", 18002), "s2")])
    assert conf.count("location = ") == 2
    assert 'location = /one {' in conf and '!= "s1"' in conf and "host.docker.internal:18001" in conf
    assert 'location = /two {' in conf and '!= "s2"' in conf and "host.docker.internal:18002" in conf
    assert "location / {\n        return 404;" in conf
    assert conf.count("{") == conf.count("}")


@pytest.mark.parametrize("hostname", [None, "bots.example.com"])
def test_tunnel_compose(hostname):
    compose = yaml.safe_load(devmenu.tunnel_compose_yml(hostname))
    cloudflared = compose["services"]["cloudflared"]
    assert compose["services"]["gate"]["restart"] == "no"
    if hostname:
        assert cloudflared["command"] == "tunnel --no-autoupdate run"
        assert cloudflared["environment"] == ["TUNNEL_TOKEN"]
        assert cloudflared["labels"] == {devmenu.NAMED_LABEL: hostname}
    else:
        assert cloudflared["command"].endswith("--url http://gate:80")
        assert "labels" not in cloudflared


def test_is_tunnel_url(monkeypatch):
    assert devmenu.is_tunnel_url("https://able-baker-charlie.trycloudflare.com/hook")
    assert not devmenu.is_tunnel_url("https://api.trycloudflare.com/hook")
    assert not devmenu.is_tunnel_url("https://prod.example.com/hook")
    monkeypatch.setattr(devmenu.CFG, "tunnel_hostname", "bots.example.com")
    assert devmenu.is_tunnel_url("https://bots.example.com/hook")
    assert not devmenu.is_tunnel_url("https://bots.example.com.evil.net/hook")


def test_tunnel_token(tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("  abc \n")
    monkeypatch.setattr(devmenu.CFG, "tunnel_token_file", token)
    assert devmenu.tunnel_token() == "abc"
    monkeypatch.setenv("DEVMENU_TUNNEL_TOKEN", "env")
    assert devmenu.tunnel_token() == "env"


# ---------------------------------------------------------------- CLI

def test_help_runs():
    out = subprocess.run([sys.executable, devmenu.__file__, "--help"], capture_output=True, text=True)
    assert out.returncode == 0 and "devmenu doctor" in out.stdout


def test_port_clashes():
    clashes = devmenu.port_clashes([("a", [8000, 8000, 3000]), ("b", [8000]), ("shared/pg", [5432]), ("c", [5432, 1])])
    assert clashes == {5432: ["shared/pg", "c"], 8000: ["a", "b"]}


def test_unlisted_projects(tmp_path, monkeypatch):
    for name in ("listed", "extra"):
        (tmp_path / name / "deploy/local").mkdir(parents=True)
        (tmp_path / name / "deploy/local/docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "alias").symlink_to(tmp_path / "listed")
    cfg = devmenu.Config(tmp_path, devmenu.DEFAULT_COMPOSE, [{"path": "listed"}], None, [])
    monkeypatch.setattr(devmenu, "CFG", cfg)
    assert [p.name for p in devmenu.unlisted_projects(devmenu.load_registry())] == ["extra"]
    monkeypatch.setattr(devmenu, "CFG", devmenu.Config(tmp_path, devmenu.DEFAULT_COMPOSE, None, None, []))
    assert devmenu.unlisted_projects(devmenu.load_registry()) == []
