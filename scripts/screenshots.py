#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["questionary>=2.0", "rich>=13", "pyyaml>=6"]
# ///
"""Render the README screenshots (docs/*.svg) from devmenu's real drawing code and made-up projects.

    scripts/screenshots.py

No Docker and no personal config are touched: the projects below are fake, and the calls that would
ask Docker are replaced. The project menu is drawn the way questionary shows it, from menu_choices().
"""
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["DEVMENU_CONFIG"] = os.devnull            # never read the personal config
sys.path.insert(0, str(ROOT))

import questionary  # noqa: E402
from rich.console import Console  # noqa: E402

import devmenu  # noqa: E402
from devmenu import Link, Project, Webhook  # noqa: E402

TUNNEL = "https://quiet-river-sample.trycloudflare.com"
H = 3600


def projects() -> list[Project]:
    home = Path("/home/dev/projects")

    def project(name, services, running, links, bots=(), health=None, uptime=0, webhooks=()):
        p = Project(name, home / name, home / name / devmenu.DEFAULT_COMPOSE, compose_name=f"{name}-local",
                    services=list(services), bot_services=list(bots), running=set(running),
                    links=[Link(f"{i:02}", t, u) for i, (t, u) in enumerate(links, 1)], webhooks=list(webhooks))
        p.health = health or {}
        p.uptime = {s: uptime for s in running}
        return p

    return [
        project("shop", ["backend", "frontend", "worker", "mailpit"], ["backend", "frontend", "worker", "mailpit"],
                [("Site", "http://localhost:10100/"), ("Admin", "http://localhost:10100/admin/"),
                 ("Swagger", "http://localhost:10100/api/docs/"), ("Mailpit", "http://localhost:10125/")],
                health={"backend": "healthy"}, uptime=3 * H),
        project("blog", ["api", "front", "redis"], [],
                [("Front", "http://localhost:10200/"), ("API", "http://localhost:10201/"),
                 ("Health", "http://localhost:10201/health")], bots=["bot"]),
        project("crm", ["app", "worker", "scheduler"], ["app", "scheduler"],
                [("App", "http://localhost:10300/"), ("Admin", "http://localhost:10300/admin/")],
                health={"app": "unhealthy"}, uptime=240),
        project("support-bot", ["app", "db-admin"], ["app", "db-admin"],
                [("Admin", "http://localhost:10400/admin/"), ("Webhook log", "http://localhost:10400/log/")],
                uptime=26 * H, webhooks=[Webhook("app", "/telegram/webhook", "TELEGRAM_BOT_TOKEN", 10400)]),
    ]


def menu(p: Project, console: Console) -> None:
    """questionary's select prompt as it looks with the first item highlighted."""
    console.print(f"[green]?[/] [bold]{p.name}:[/] [dim](Use arrow keys)[/]", highlight=False)
    first = True
    for c in devmenu.menu_choices(p):
        if isinstance(c, questionary.Separator):
            console.print(f"   [dim]{c.line}[/]", highlight=False)
        elif first:
            console.print(f" [bold magenta]»[/] [magenta]{c.title}[/]", highlight=False)
            first = False
        else:
            console.print(f"   {c.title}", highlight=False)


def main() -> None:
    devmenu.shared_status = lambda: {"postgres": True, "redis": True, "rabbitmq": True, "minio": False}
    devmenu.stale_builds = lambda p, services: {}
    devmenu.tunnel_url = lambda p: TUNNEL if p.webhooks else None
    for lang in ("en", "ru"):
        devmenu.LANG = lang
        suffix = "" if lang == "en" else ".ru"
        all_projects = projects()

        devmenu.console = Console(record=True, width=100, force_terminal=True, color_system="truecolor", file=io.StringIO())
        devmenu.print_overview(all_projects)
        devmenu.console.save_svg(str(ROOT / f"docs/overview{suffix}.svg"), title="devmenu status")

        devmenu.console = Console(record=True, width=100, force_terminal=True, color_system="truecolor", file=io.StringIO())
        bot = all_projects[-1]
        devmenu.print_project(bot)
        menu(bot, devmenu.console)
        devmenu.console.save_svg(str(ROOT / f"docs/project-menu{suffix}.svg"), title="devmenu")


if __name__ == "__main__":
    main()
