"""Shared infrastructure standard: env hosts, the plan for a machine, editing config.yml."""
import pytest
import yaml

import devmenu


@pytest.mark.parametrize("var,value,host", [
    ("DB_HOST", "mysql", "mysql"),
    ("DB_HOST", "mysql:3306", "mysql"),
    ("REDIS_URL", "redis://redis:6379/0", "redis"),
    ("DATABASE_URL", "postgres://u:p%40ss@postgres:5432/db", "postgres"),
    ("SMTP_HOST", "smtp.example.com", None),          # a real domain
    ("DB_HOST", "127.0.0.1", None),
    ("DB_HOST", "192.168.1.44", "192.168.1.44"),       # tied to one machine: doctor flags it
    ("DB_HOST", "192.168.1.44:5432", "192.168.1.44"),
    ("DATABASE_URL", "postgres://u:p@10.0.0.5/db", "10.0.0.5"),
    ("DB_HOST", "::1", None),
    ("DB_HOST", "0.0.0.0", None),
    ("DB_HOST", "localhost", None),
    ("DB_HOST", "host.docker.internal", None),
    ("BUSINESS_HOST", "127.0.0.1:10400,localhost:10400", None),   # a list, not a host
    ("DB_NAME", "mysql", None),                       # not a *HOST variable, not a URL
    ("DB_HOST", "", None),
    ("DB_HOST", None, None),
    ("API_URL", "http://[::1", None),                  # malformed URL
])
def test_env_host(var, value, host):
    assert devmenu.env_host(var, value) == host


def net(*aliases, dns=()):
    return {"aliases": set(aliases), "names": set(aliases) | set(dns)}


def test_contract_plan():
    attached = {
        "mariadb": {"home_shared-net": net("mariadb", dns=["mariadb", "7c72"])},
        "redis": {"home_shared-net": net("redis"), "devmenu-shared": net(dns=["redis"])},
    }
    plan = devmenu.contract_plan(["devmenu-shared", "home_shared-net"], {"home_shared-net"}, attached,
                                 {"mysql": "mariadb", "redis": "redis"})
    assert plan == [
        ("create", "devmenu-shared"),
        ("connect", "mariadb", "devmenu-shared", ["mysql"]),
        ("reconnect", "mariadb", "home_shared-net", ["mariadb", "mysql"]),   # keeps compose's alias
    ]


def test_contract_plan_nothing_to_do():
    attached = {"postgres": {"devmenu-shared": net(dns=["postgres"])}}
    assert devmenu.contract_plan(["devmenu-shared"], {"devmenu-shared"}, attached, {"postgres": "postgres"}) == []


def test_contract_aliases(monkeypatch):
    monkeypatch.setattr(devmenu.CFG, "shared_aliases", {"mysql": "mariadb", "minio": "gone"})
    assert devmenu.contract_aliases(["postgres", "mariadb", "mailhog"]) == {"postgres": "postgres", "mysql": "mariadb"}


CONFIG = """\
# my settings
projects_dir: ~/projects

shared:
  compose: ~/docker-compose.yaml   # infra
  containers: [postgres, mariadb]
  aliases:
    old: value
  legacy_networks: [x]

# Port ranges: block 101xx
tunnel:
  hostname: bots.example.com
"""


def test_update_shared_block_keeps_comments():
    new = devmenu.update_shared_block(CONFIG, {"aliases": {"mysql": "mariadb"}, "legacy_networks": ["on"]})
    data = yaml.safe_load(new)
    assert data["shared"] == {"compose": "~/docker-compose.yaml", "containers": ["postgres", "mariadb"],
                              "aliases": {"mysql": "mariadb"}, "legacy_networks": ["on"]}
    assert data["tunnel"] == {"hostname": "bots.example.com"}
    for line in ("# my settings", "  compose: ~/docker-compose.yaml   # infra", "# Port ranges: block 101xx"):
        assert line in new
    assert "old: value" not in new


def test_update_shared_block_adds_the_block():
    data = yaml.safe_load(devmenu.update_shared_block("projects_dir: ~/p\n", {"aliases": {}}))
    assert data == {"projects_dir": "~/p", "shared": {"aliases": {}}}


def test_update_shared_block_refuses_flow_style():
    with pytest.raises(ValueError):
        devmenu.update_shared_block("shared: {compose: x}\n", {"aliases": {}})


def test_config_rejects_option_like_names(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yml"
    cfg.write_text("shared:\n  network: --help\n")
    monkeypatch.setattr(devmenu, "CONFIG", cfg)
    with pytest.raises(SystemExit):
        devmenu.load_config()
    cfg.write_text("shared:\n  aliases: {mysql: mariadb}\n  legacy_networks: [infra_shared]\n")
    c = devmenu.load_config()
    assert (c.shared_network, c.shared_aliases, c.legacy_networks) == ("devmenu-shared", {"mysql": "mariadb"}, ["infra_shared"])


def test_missing_env(tmp_path):
    root = tmp_path / "shop"
    (root / "deploy/local").mkdir(parents=True)
    (root / ".env.example").write_text("A=\n")
    (root / "deploy/local/.env.example").write_text("B=\n")
    (root / "deploy/local/.env").write_text("B=1\n")
    (root / "deploy/local/.env").unlink()
    p = devmenu.Project(name="shop", root=root, compose=root / "deploy/local/docker-compose.yml")
    assert devmenu.missing_env(p) == [(root / ".env", root / ".env.example")]   # compose .env is optional
    p.unset_vars = ["B"]
    assert devmenu.missing_env(p) == [(root / ".env", root / ".env.example"),
                                      (root / "deploy/local/.env", root / "deploy/local/.env.example")]


@pytest.mark.parametrize("value", ["myapp://internal_callback", "com.example.app://result"])
def test_env_host_ignores_app_schemes(value):
    assert devmenu.env_host("REDIRECT_URI", value) is None


def test_env_host_scheme_with_driver():
    assert devmenu.env_host("DATABASE_URL", "postgresql+asyncpg://u:p@postgres/db") == "postgres"


def test_network_aliases():
    attached = {"mariadb": {"devmenu-shared": net("mariadb", "mysql")}, "redis": {"other": net("redis")}}
    assert devmenu.network_aliases(attached, "devmenu-shared") == {"mysql": "mariadb"}
