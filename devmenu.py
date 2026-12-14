#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["questionary>=2.0", "rich>=13", "pyyaml>=6"]
# ///
"""devmenu — an interactive menu for the local Docker Compose stacks of your projects.

The source of truth about a stack is the project's own `deploy/local/docker-compose.yml`:
compose project name, ports and links (labels `devmenu.link.NN: "Title|URL"`).
Settings live in ~/.config/devmenu/config.yml (see config.example.yml); this file is only the menu logic.
https://github.com/kevinblo/devmenu — Apache-2.0.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import questionary
import yaml
from rich.console import Console
from rich.style import Style
from rich.table import Table
from rich.text import Text

CONFIG = Path(os.environ.get("DEVMENU_CONFIG")
              or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "devmenu/config.yml")
DEFAULT_COMPOSE = "deploy/local/docker-compose.yml"
LINK_PREFIX = "devmenu.link."
WEBHOOK_LABEL = "devmenu.webhook"          # "/path|TOKEN_VAR[|SECRET_VAR]"
TUNNEL_URL_RE = re.compile(r"https://[a-z0-9]+(?:-[a-z0-9]+)+\.trycloudflare\.com")  # not api.trycloudflare.com
HOSTNAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
# The shared infrastructure standard (README, "Shared infrastructure standard"): stacks reach shared
# services over this external network under these host names; devmenu makes every machine match.
SHARED_NETWORK = "devmenu-shared"
STANDARD_HOSTS = ("postgres", "mysql", "redis", "rabbitmq", "minio")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")      # docker network / service names
ENV_HOST_RE = re.compile(r"([a-z0-9][a-z0-9_-]*)(?::\d+)?")  # DB_HOST=mysql or mysql:3306, no dots
LOCAL_HOSTS = {"localhost", "host.docker.internal"}
# URL schemes whose host is a server (an app's own scheme like myapp://callback is not)
NETWORK_SCHEMES = {"http", "https", "ws", "wss", "postgres", "postgresql", "mysql", "mariadb", "redis", "rediss",
                   "amqp", "amqps", "mongodb", "s3", "smtp", "smtps", "tcp"}
UNSET_VAR_RE = re.compile(r'The "(\w+)" variable is not set')
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "devmenu"
BUILD_STATE = STATE_DIR / "builds.json"
TUNNEL_DIR = STATE_DIR / "tunnel"        # <compose project>/docker-compose.yml + nginx.conf
# Files an image depends on: dependency manifests and the Dockerfile. Local stacks mount the code
# as a volume, so code edits need no rebuild and are not part of the fingerprint.
BUILD_INPUTS = ("Dockerfile*", "*.dockerfile", "requirements*.txt", "requirements/*.txt",
                "pyproject.toml", "uv.lock", "poetry.lock", "Pipfile", "Pipfile.lock",
                "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                "composer.json", "composer.lock", "go.mod", "go.sum", "Gemfile", "Gemfile.lock")

console = Console()


# ---------------------------------------------------------------- i18n

# Messages are written in English inside tr("…"); RU maps them to Russian. Keep every tr() argument
# a single plain string literal (no f-strings, no implicit concatenation): tests/test_i18n.py
# finds them with a regex and checks that each one has a translation with the same placeholders.
RU: dict[str, str] = {
    # config / common
    "devmenu: error in {path}: {err}": "devmenu: ошибка в {path}: {err}",
    "{question} [dim](no terminal, using the default: {answer})[/]":
        "{question} [dim](нет терминала — по умолчанию: {answer})[/]",
    "yes": "да",
    "no": "нет",
    # webhook label
    '{label} on {service}: needs "/path|TOKEN_VAR" and a published port':
        '{label} у {service}: нужен "/путь|ПЕРЕМЕННАЯ" и опубликованный порт',
    "{var} on {service}: Telegram accepts only A-Z a-z 0-9 _ -, up to 256 characters; using a random secret":
        "{var} у {service}: Telegram принимает только A-Z a-z 0-9 _ -, до 256 символов — беру случайный секрет",
    # ports / shared infra
    "{port} is taken by container/stack «{owner}»": "{port} занят контейнером/стеком «{owner}»",
    "{port} is taken by a host process (ss -ltnp 'sport = :{port}')":
        "{port} занят процессом на хосте (ss -ltnp 'sport = :{port}')",
    "Shared infrastructure is not running: {names}": "Не запущена общая инфраструктура: {names}",
    "Start the stack anyway?": "Всё равно поднять стек?",
    "Start it from {path}?": "Поднять из {path}?",
    # up / build
    "Port conflict:": "Конфликт портов:",
    "Ports are overridden in {path}/.env": "Порты переопределяются в {path}/.env",
    "Start anyway?": "Всё равно поднять?",
    "forced": "принудительно",
    "dependencies/Dockerfile changed": "изменились зависимости/Dockerfile",
    "Rebuilding ({reason}): {services}": "Пересборка ({reason}): {services}",
    "Build failed, starting on the previous images": "Сборка упала — поднимаю на прежних образах",
    # tunnel
    "Webhook tunnel not started: {var} of service {service} is empty":
        "Webhook-туннель не поднят: пустой {var} у сервиса {service}",
    "put the token into the stack's env file": "впишите токен в env-файл стека",
    "Service {service} is not running: the tunnel will start, but the webhook will fail":
        "Сервис {service} не запущен — туннель поднимется, но webhook будет падать",
    "Bot: [bold]@{name}[/]   current webhook: {url}": "Бот: [bold]@{name}[/]   текущий webhook: {url}",
    "not set": "не задан",
    "The webhook does not point to a devmenu tunnel. This may be a production bot!":
        "Webhook указывает не на туннель devmenu — возможно, это боевой бот!",
    "Start the tunnel and switch the webhook to it?": "Поднять туннель и переключить webhook на него?",
    "cloudflared gave no URL within 40 s": "cloudflared не выдал URL за 40 с",
    "see the logs:": "см. логи:",
    "Waiting for the tunnel to come up…": "Жду, пока туннель станет доступен…",
    "the tunnel is left running, try the menu item again": "туннель оставлен, повторите пункт меню",
    "{err}, retrying in 5 s": "{err} — повтор через 5 с",
    "Only POST with the secret from setWebhook gets through. A webhook set outside devmenu (e.g. in the project's admin) gets 403: restart the tunnel.":
        "Пропускается только POST с секретом из setWebhook; webhook, заданный в обход devmenu (админка проекта), получит 403 — переподнимите туннель.",
    "Delete the bot's webhook (otherwise Telegram keeps piling up delivery errors)?":
        "Удалить webhook у бота (иначе Telegram копит ошибки доставки)?",
    "webhook deleted": "webhook удалён",
    "{label} on {service}: path {path} is already used by another bot":
        "{label} у {service}: путь {path} уже занят другим ботом",
    "Named tunnel {host}: no token (DEVMENU_TUNNEL_TOKEN or tunnel.token_file)":
        "Named tunnel {host}: нет токена (DEVMENU_TUNNEL_TOKEN или tunnel.token_file)",
    "Named tunnel {host} is used by {owner}: stop that tunnel first":
        "Named tunnel {host} занят стеком {owner} — сначала остановите тот туннель",
    "{url} does not answer through the gate: check that the hostname routes to http://gate:80 in Cloudflare":
        "{url} не отвечает через шлюз — проверьте, что в Cloudflare hostname ведёт на http://gate:80",
    "the webhook no longer points to a tunnel ({url}), leaving it alone":
        "webhook уже не туннельный ({url}) — не трогаю",
    # pick service
    "all services": "все сервисы",
    "← back": "← назад",
    # states
    "up": "поднят",
    "partial": "частично",
    "stopped": "остановлен",
    "error": "ошибка",
    "no stack": "нет стека",
    # overview
    "[yellow]No projects found[/] in {dir} (looking for */{compose}). Settings: {config}":
        "[yellow]Проектов не найдено[/] в {dir} (ищется */{compose}). Настройки: {config}",
    "Local stacks": "Локальные стеки",
    "shared infra: {infra}": "общая инфра: {infra}",
    "Project": "Проект",
    "State": "Состояние",
    "Services": "Сервисы",
    "Links (click)": "Ссылки (клик)",
    "Uptime": "Аптайм",
    "{n}d": "{n} д",
    "{n}h": "{n} ч",
    "{n}m": "{n} мин",
    "{n}s": "{n} с",
    "unhealthy: {services}": "unhealthy: {services}",
    "starting: {services}": "стартует: {services}",
    "healthy": "healthy",
    "unhealthy": "unhealthy",
    "starting": "стартует",
    "missing {path}": "нет {path}",
    " +bot {up}/{total}": " +бот {up}/{total}",
    "(profile bot)": "(профиль bot)",
    # project menu
    "▶ Start stack": "▶ Поднять стек",
    " — rebuild: {services}": " — пересобрать: {services}",
    "▶ Apply changes (compose, .env, dependencies){hint}": "▶ Применить изменения (compose, .env, зависимости){hint}",
    "⟳ Rebuild images and start": "⟳ Пересобрать образы и поднять",
    "▶ Start stack with bots (profile bot)": "▶ Поднять стек с ботами (profile bot)",
    "■ Stop stack": "■ Остановить стек",
    "↻ Restart service…": "↻ Перезапустить сервис…",
    "☰ Logs…": "☰ Логи…",
    "⌨ Shell into service…": "⌨ Shell в сервис…",
    "⚙ Init (databases, vhosts, buckets, seed)": "⚙ Init (БД, vhost, бакеты, seed)",
    "⇄ Webhook tunnel: start (public HTTPS → bot)": "⇄ Webhook-туннель: поднять (публичный HTTPS → бот)",
    "⇄ Webhook tunnel: restart  {url}": "⇄ Webhook-туннель: переподнять  {url}",
    "⇄ Webhook tunnel: stop": "⇄ Webhook-туннель: остановить",
    "── links ──": "── ссылки ──",
    "🌐 Open all links": "🌐 Открыть все ссылки",
    "← Back": "← Назад",
    "Which service to restart?": "Какой сервис перезапустить?",
    "Logs of which service? (Ctrl+C to exit)": "Логи какого сервиса? (Ctrl+C — выход)",
    "Shell into which service?": "Shell в какой сервис?",
    # main menu
    "No settings ({path}). Run the first-time setup (devmenu init)?":
        "Нет настроек ({path}). Пройти первую настройку (devmenu init)?",
    "↻ Refresh": "↻ Обновить",
    "✕ Exit": "✕ Выход",
    "Project:": "Проект:",
    # init
    "devmenu init is interactive: run it in a terminal": "devmenu init интерактивный — запустите в терминале",
    "{path} already exists: its values are the defaults.": "Уже есть {path} — текущие значения подставлены по умолчанию.",
    "Projects folder:": "Папка с проектами:",
    "No such folder: {path}": "Нет каталога {path}",
    "Where the local stack lives inside a project:": "Где в проекте лежит локальный стек:",
    "Projects found: {n}": "Найдено проектов: {n}",
    " [yellow](no */{compose}: see “Adding a project” in the README)[/]":
        " [yellow](нет */{compose} — см. «Подключение проекта» в README)[/]",
    "Project list:": "Список проектов:",
    "discover on every run (new projects appear by themselves)":
        "искать автоматически при каждом запуске (новые появятся сами)",
    "keep the selected ones (order and names can be edited in the config)":
        "зафиксировать выбранные (порядок и имена можно править в конфиге)",
    "Which projects to show:": "Какие проекты показывать:",
    "Shared infrastructure is one compose file with the databases/brokers that all stacks use; devmenu checks it before up and offers to start it.":
        "Общая инфраструктура — один compose-файл с БД/брокерами, которыми пользуются все стеки; devmenu проверяет её перед up и предлагает поднять.",
    "Compose file of the shared infrastructure (empty: none):": "Compose-файл общей инфраструктуры (пусто — нет):",
    "Cannot read {path}:": "Не читается {path}:",
    "Which services must be up before up:": "Какие сервисы обязательны перед up:",
    "# devmenu settings, written by `devmenu init`. Annotated template: config.example.yml":
        "# Настройки devmenu — создано `devmenu init`, шаблон с пояснениями: config.example.yml",
    "Overwrite (the old one is kept as config.yml.bak)?": "Перезаписать (старый сохранится как config.yml.bak)?",
    "Saved: {path}": "Сохранено: {path}",
    "Create the devmenu command ({link} → {target})?": "Сделать команду devmenu ({link} → {target})?",
    "Done": "Готово",
    " (add {dir} to PATH)": " — добавьте {dir} в PATH",
    "Next: [bold]devmenu[/] for the menu, [bold]devmenu status[/] for the table.":
        "Дальше: [bold]devmenu[/] — меню, [bold]devmenu status[/] — таблица.",
    # doctor
    "docker is not in PATH": "docker не найден в PATH",
    "Docker daemon is not reachable: {err}": "Docker-демон недоступен: {err}",
    "Docker {version}": "Docker {version}",
    "docker compose (v2 plugin) is missing": "нет docker compose (плагин v2)",
    "Docker Compose {version}": "Docker Compose {version}",
    "Config: {path}": "Конфиг: {path}",
    "No config {path}: using defaults (run devmenu init)": "Нет конфига {path} — значения по умолчанию (запустите devmenu init)",
    "Projects folder does not exist: {path}": "Нет папки проектов: {path}",
    "shared.containers not found in {path}: {names}": "shared.containers нет в {path}: {names}",
    "Shared infrastructure: {path}": "Общая инфраструктура: {path}",
    "Shared service {name} is not running": "Общий сервис {name} не запущен",
    "Named tunnel: {host}": "Named tunnel: {host}",
    "No projects found in {dir} (looking for */{compose})": "Проектов не найдено в {dir} (ищется */{compose})",
    "{name}: no `name:` in the compose file, the project is named after its folder ({folder})":
        "{name}: в compose-файле нет `name:`, проект назван по каталогу ({folder})",
    "{name}: compose name {compose} is also used by {other}": "{name}: имя compose {compose} уже у {other}",
    "{name} (not in the list)": "{name} (нет в списке)",
    "A value with a quote ' cannot be written safely: enter it by hand later.":
        "Значение с кавычкой ' нельзя безопасно записать: впишите его потом вручную.",
    "Cannot edit {path} safely: add these keys under shared: by hand:":
        "Не получается безопасно изменить {path}: добавьте эти ключи в shared: вручную:",
    "Check again: devmenu doctor": "Проверьте ещё раз: devmenu doctor",
    "Created {file}: check the values copied from the example.": "Создан {file}: проверьте значения, скопированные из примера.",
    "No shared infrastructure in the config: run devmenu init": "В конфиге нет общей инфраструктуры: запустите devmenu init",
    "Shared infrastructure: {what}": "Общая инфраструктура: {what}",
    "created the network {net}": "создана сеть {net}",
    "Apply?": "Применить?",
    "Apply? Reconnecting a service drops its open connections for a moment.":
        "Применить? Переподключение сервиса на мгновение рвёт его открытые соединения.",
    "{service} is on {net} as {names}": "{service} в {net} под именем {names}",
    "Shared infrastructure: {err}": "Общая инфраструктура: {err}",
    "Shared services are not running: devmenu applies the standard on the next up.":
        "Общие сервисы не запущены: devmenu применит стандарт при следующем up.",
    "Standard: shared services are on {nets} under their standard names":
        "Стандарт: общие сервисы в {nets} под стандартными именами",
    "Standard: {what} (fixed by devmenu doctor --fix or by the next up)":
        "Стандарт: {what} (исправит devmenu doctor --fix или следующий up)",
    "devmenu doctor --fix is interactive: run it in a terminal": "devmenu doctor --fix интерактивный: запустите его в терминале",
    "network {net} does not exist": "нет сети {net}",
    "skip": "пропустить",
    "{name}: create {file} from {example}?": "{name}: создать {file} из {example}?",
    "{name}: network {net} is not the standard {std}": "{name}: сеть {net}, а стандартная — {std}",
    "{name}: no {file} (there is {example})": "{name}: нет {file} (есть {example})",
    ": run Init, its init.sh creates it": ": запустите Init, его создаёт init.sh",
    "{name}: variables without a value: {vars}": "{name}: переменные без значения: {vars}",
    "{name}: {service} {var} is the address {host}: it exists on one machine only, use a host name":
        "{name}: {service} {var} — адрес {host}: он есть только на одной машине, нужно имя хоста",
    "{path}: declare the network {net} as external: true, or compose and devmenu will both try to own it":
        "{path}: объявите сеть {net} как external: true, иначе её будут создавать и compose, и devmenu",
    "{name}: {service} needs the host {host} ({var}), no shared service answers to it":
        "{name}: {service} нужен хост {host} ({var}), но ни один общий сервис под этим именем не отвечает",
    "{name}: {service} {var} points at {host}, not a standard host ({hosts})":
        "{name}: {service} {var} указывает на {host}, а это не стандартный хост ({hosts})",
    "{projects} need the host {host}. Which shared service is it?": "{projects}: нужен хост {host}. Какой это общий сервис?",
    "{projects} use the network {net}, not {std}. Attach the shared infrastructure to {net} as well, until they move?":
        "{projects}: используют сеть {net}, а не {std}. Подключить общую инфраструктуру и к {net}, пока проекты не переедут?",
    "{service} is not on {net} as {names}": "{service} нет в {net} под именем {names}",
    "shared/{service}": "общая инфра/{service}",
    "Port {port} is published by: {owners}": "Порт {port} публикуют: {owners}",
    "Ports: no overlaps between {n} stacks": "Порты: пересечений нет (стеков: {n})",
    "Port overlaps (the stacks cannot run at the same time; ports are set in each project's compose / .env):":
        "Пересечения портов (такие стеки не поднять одновременно; порты задаются в compose / .env проекта):",
    "  port {port}: {owners}": "  порт {port}: {owners}",
    "{name}: external network {net} does not exist (docker network create {net})":
        "{name}: нет внешней сети {net} (docker network create {net})",
    "{name}: bot {service} has an empty {var}": "{name}: у бота {service} пустой {var}",
    ", {n} webhook bot(s)": ", webhook-ботов: {n}",
    "{name}: {services} services, {links} links": "{name}: сервисов {services}, ссылок {links}",
    "Failures: {n}": "Ошибок: {n}",
    "All good": "Всё в порядке",
    # cli
    "No project {name}. Available: {names}": "Нет проекта {name}. Есть: {names}",
    "{name} has no label {label}": "У {name} нет label {label}",
}


def detect_lang(configured: str | None = None) -> str:
    """DEVMENU_LANG, then `lang:` from the config, then the locale (LC_ALL/LC_MESSAGES/LANG)."""
    for value in (os.environ.get("DEVMENU_LANG"), configured,
                  os.environ.get("LC_ALL"), os.environ.get("LC_MESSAGES"), os.environ.get("LANG")):
        if value:
            return "ru" if value.lower().startswith("ru") else "en"
    return "en"


LANG = detect_lang()


def tr(text: str, **kw) -> str:
    """Translate a message and fill in its {placeholders}."""
    if LANG == "ru":
        text = RU.get(text, text)
    return text.format(**kw) if kw else text


# ---------------------------------------------------------------- model

@dataclass
class Link:
    order: str
    title: str
    url: str


@dataclass
class Webhook:
    service: str
    path: str        # webhook path in the app, e.g. /bot/webhook.php
    token_var: str   # service environment variable holding the bot token
    port: int        # the service's published host port: the tunnel points there
    token: str = field(default="", repr=False)
    # Secret that the app itself checks against X-Telegram-Bot-Api-Secret-Token. When set, the tunnel
    # gives Telegram this one instead of a random one, otherwise the app would reject the updates.
    secret: str = field(default="", repr=False)


@dataclass
class Project:
    name: str
    root: Path
    compose: Path
    compose_name: str = ""
    services: list[str] = field(default_factory=list)       # without profiles
    bot_services: list[str] = field(default_factory=list)   # profiles: [bot]
    ports: list[int] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    builds: dict[str, dict] = field(default_factory=dict)  # service -> build section
    images: dict[str, str] = field(default_factory=dict)   # service -> name of the image it builds
    webhooks: list[Webhook] = field(default_factory=list)   # labels devmenu.webhook[.<name>]
    networks: list[str] = field(default_factory=list)       # external networks the stack needs
    warnings: list[str] = field(default_factory=list)       # label problems, shown by menu and doctor
    hosts: list[tuple[str, str, str]] = field(default_factory=list)  # (service, env var, host) outside the stack
    unset_vars: list[str] = field(default_factory=list)     # ${VAR} without a value or default
    running: set[str] = field(default_factory=set)
    exited: set[str] = field(default_factory=set)
    health: dict[str, str] = field(default_factory=dict)    # service -> healthy | unhealthy | starting
    uptime: dict[str, int] = field(default_factory=dict)    # running service -> seconds since start
    error: str = ""

    @property
    def init_script(self) -> Path:
        return self.compose.parent / "init.sh"

    def dc(self, *args: str, profiles: bool = False) -> list[str]:
        cmd = ["docker", "compose", "-f", str(self.compose)]
        if profiles:
            cmd += ["--profile", "*"]
        return cmd + list(args)

    @property
    def state(self) -> str:
        if self.error == "missing":
            return "missing"
        if self.error:
            return "error"
        main_up = [s for s in self.services if s in self.running]
        if not main_up and not (self.running & set(self.bot_services)):
            return "down"
        if len(main_up) == len(self.services) and not (self.exited & set(self.services)):
            return "up"
        return "partial"


def confirm(question: str, default: bool) -> bool:
    """Yes/no. Without a terminal (`! devmenu …` from an AI assistant, cron, a pipe) questionary dies
    with EOFError, so take the default and print it. That is why dangerous questions
    (foreign webhook, busy ports) must have default=False."""
    if not sys.stdin.isatty():
        console.print(tr("{question} [dim](no terminal, using the default: {answer})[/]",
                         question=question, answer=tr("yes") if default else tr("no")))
        return default
    return bool(questionary.confirm(question, default=default).ask())


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


@dataclass
class Config:
    projects_dir: Path
    compose_path: str                     # path to the stack inside a project
    projects: list[dict] | None           # explicit list; None means discover in projects_dir
    shared_compose: Path | None           # shared infrastructure (databases, brokers …), optional
    shared_containers: list[str]
    lang: str | None = None
    tunnel_hostname: str | None = None    # named Cloudflare tunnel; None means quick tunnels
    tunnel_token_file: Path | None = None
    shared_network: str = SHARED_NETWORK
    shared_aliases: dict[str, str] = field(default_factory=dict)   # standard host -> shared service
    legacy_networks: list[str] = field(default_factory=list)       # old network names still in use


def load_config() -> Config:
    """Read config.yml. No file means defaults: ~/projects, auto-discovery, no shared infra."""
    data: dict = {}
    if CONFIG.exists():
        try:
            data = yaml.safe_load(CONFIG.read_text()) or {}
        except yaml.YAMLError as e:
            sys.exit(tr("devmenu: error in {path}: {err}", path=CONFIG, err=e))
    shared = data.get("shared") or {}
    tunnel = data.get("tunnel") or {}
    hostname = str(tunnel.get("hostname") or "").strip().lower() or None
    if hostname and not HOSTNAME_RE.fullmatch(hostname):     # it goes into the generated compose file
        sys.exit(tr("devmenu: error in {path}: {err}", path=CONFIG, err=f"tunnel.hostname: {hostname!r}"))

    def expand(v) -> Path:
        return Path(os.path.expandvars(os.path.expanduser(str(v))))

    def names(key: str, values) -> list[str]:   # they become docker arguments: no options, no junk
        bad = [v for v in values if not NAME_RE.fullmatch(str(v))]
        if bad:
            sys.exit(tr("devmenu: error in {path}: {err}", path=CONFIG, err=f"shared.{key}: {bad[0]!r}"))
        return [str(v) for v in values]

    aliases = shared.get("aliases") or {}
    if not isinstance(aliases, dict):
        sys.exit(tr("devmenu: error in {path}: {err}", path=CONFIG, err="shared.aliases"))
    names("aliases", [*aliases, *aliases.values()])

    return Config(
        projects_dir=expand(data.get("projects_dir", "~/projects")),
        compose_path=str(data.get("compose_path", DEFAULT_COMPOSE)),
        projects=data.get("projects"),
        shared_compose=expand(shared["compose"]) if shared.get("compose") else None,
        shared_containers=[str(c) for c in shared.get("containers") or []],
        lang=data.get("lang"),
        tunnel_hostname=hostname,
        tunnel_token_file=expand(tunnel["token_file"]) if tunnel.get("token_file") else None,
        shared_network=names("network", [shared.get("network") or SHARED_NETWORK])[0],
        shared_aliases={str(k): str(v) for k, v in aliases.items()},
        legacy_networks=names("legacy_networks", shared.get("legacy_networks") or []),
    )


CFG = load_config()
LANG = detect_lang(CFG.lang)


def discover(cfg: Config) -> list[Project]:
    """Projects when there is no explicit list: folders in projects_dir (and one level deeper, for
    monorepos like app/app-backend) that contain compose_path. The name is the top-level folder."""
    found: dict[str, Project] = {}
    if not cfg.projects_dir.is_dir():
        return []
    for compose in sorted(cfg.projects_dir.glob("*/" + cfg.compose_path)) + \
            sorted(cfg.projects_dir.glob("*/*/" + cfg.compose_path)):
        root = Path(str(compose)[: -len(cfg.compose_path)].rstrip("/"))
        rel = root.relative_to(cfg.projects_dir)
        if len(rel.parts) > 2:
            continue
        name = rel.parts[0] if rel.parts[0] not in found else str(rel)
        found.setdefault(name, Project(name=name, root=root, compose=compose))
    return list(found.values())


def load_registry() -> list[Project]:
    if CFG.projects is None:
        return discover(CFG)
    projects = []
    for item in CFG.projects:
        root = CFG.projects_dir / item["path"]
        compose = root / item.get("compose", CFG.compose_path)
        projects.append(Project(name=item.get("name") or Path(item["path"]).name, root=root, compose=compose))
    return projects


def inspect(p: Project) -> Project:
    """Read the resolved compose config and the current state of the containers."""
    p.error = ""
    if not p.compose.exists():
        p.error = "missing"
        return p
    cfg = run(p.dc("config", "--format", "json", profiles=True))
    if cfg.returncode != 0:
        p.error = cfg.stderr.strip().splitlines()[-1] if cfg.stderr.strip() else "compose config failed"
        return p
    conf = json.loads(cfg.stdout)
    p.unset_vars = sorted(set(UNSET_VAR_RE.findall(cfg.stderr)))
    p.compose_name = conf.get("name", "")
    p.services, p.bot_services, p.ports, p.links, p.builds, p.images = [], [], [], [], {}, {}
    p.webhooks, p.warnings, p.hosts = [], [], []
    p.networks = sorted(n.get("name") or key for key, n in (conf.get("networks") or {}).items()
                        if n and n.get("external"))
    for name, svc in conf.get("services", {}).items():
        if svc.get("build"):
            p.builds[name] = svc["build"]
            p.images[name] = svc.get("image") or f"{p.compose_name}-{name}"
        (p.bot_services if svc.get("profiles") else p.services).append(name)
        for var, val in (svc.get("environment") or {}).items():
            host = env_host(var, val)
            if host and host not in conf["services"]:
                p.hosts.append((name, var, host))
        for port in svc.get("ports", []) or []:
            if port.get("published"):
                p.ports.append(int(port["published"]))
        for key, val in (svc.get("labels") or {}).items():
            if key.startswith(LINK_PREFIX) and "|" in val:
                title, url = val.split("|", 1)
                p.links.append(Link(key[len(LINK_PREFIX):], title.strip(), url.strip()))
            elif key == WEBHOOK_LABEL or key.startswith(WEBHOOK_LABEL + "."):
                w, warning = parse_webhook(name, svc, val)
                if w and any(o.path == w.path for o in p.webhooks):
                    w, warning = None, tr("{label} on {service}: path {path} is already used by another bot",
                                          label=key, service=name, path=w.path)
                if warning:
                    p.warnings.append(warning)
                if w:
                    p.webhooks.append(w)
    p.links.sort(key=lambda link: link.order)
    p.ports.sort()
    refresh_state(p)
    return p


def parse_webhook(name: str, svc: dict, label: str) -> tuple[Webhook | None, str]:
    """Label "/path|TOKEN_VAR[|SECRET_VAR]" -> webhook, or a warning for the user."""
    path, var, secret_var = ([x.strip() for x in label.split("|")] + ["", ""])[:3]
    published = [int(pt["published"]) for pt in svc.get("ports") or [] if pt.get("published")]
    # The path ends up in the nginx config: allow only safe characters.
    if not re.fullmatch(r"/[A-Za-z0-9._~/-]*", path) or not var or not published:
        return None, tr('{label} on {service}: needs "/path|TOKEN_VAR" and a published port',
                        label=WEBHOOK_LABEL, service=name)
    env = svc.get("environment") or {}
    secret = str(env.get(secret_var) or "") if secret_var else ""
    warning = ""
    if secret and not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", secret):
        warning = tr("{var} on {service}: Telegram accepts only A-Z a-z 0-9 _ -, up to 256 characters; using a random secret",
                     var=secret_var, service=name)
        secret = ""
    return Webhook(name, path, var, published[0], str(env.get(var) or ""), secret), warning


DURATION_UNITS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800,
                  "month": 2592000, "year": 31536000}
STATUS_RE = re.compile(r"Up (?:(\d+)|About an?|Less than a) (second|minute|hour|day|week|month|year)s?")
HEALTH_RE = re.compile(r"\((healthy|unhealthy|health: starting)\)")


def env_host(var: str, value) -> str | None:
    """The host an env var points at: DB_HOST=mysql, REDIS_URL=redis://redis:6379/0, or an IP address
    (DB_HOST=192.168.1.44: tied to one machine, so doctor flags it). Loopback, real domains and lists
    give None."""
    value = str(value or "").strip()
    host = None
    if "://" in value:
        try:
            url = urllib.parse.urlsplit(value)
            host = url.hostname if url.scheme.split("+")[0] in NETWORK_SCHEMES else None
        except ValueError:
            return None
    elif var.upper().endswith("HOST") and "," not in value and " " not in value:
        host = value.lower()
        if host.count(":") == 1:             # host:port; more colons is an IPv6 address
            host = host.split(":")[0]
        host = host.strip("[]")
    if not host or host in LOCAL_HOSTS:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host if ENV_HOST_RE.fullmatch(host) and not host.isdigit() else None
    return None if ip.is_loopback or ip.is_unspecified else str(ip)


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def parse_status(status: str) -> tuple[int | None, str]:
    """`docker ps` Status, e.g. "Up 3 hours (healthy)" -> (10800, "healthy").

    Docker prints a rounded human duration: "Less than a second", "About an hour", "2 weeks".
    That is precise enough for a table, and it saves a `docker inspect` per container.
    """
    up = STATUS_RE.search(status)
    seconds = None
    if up:
        seconds = (int(up[1]) if up[1] else (0 if "Less" in up[0] else 1)) * DURATION_UNITS[up[2]]
    health = HEALTH_RE.search(status)
    return seconds, (health[1].replace("health: ", "") if health else "")


def refresh_state(p: Project) -> None:
    p.running, p.exited, p.health, p.uptime = set(), set(), {}, {}
    if not p.compose_name:
        return
    ps = run(["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={p.compose_name}",
              "--format", '{{.Label "com.docker.compose.service"}}\t{{.State}}\t{{.Status}}'])
    for line in ps.stdout.splitlines():
        svc, st, status = (line.split("\t") + ["", ""])[:3]
        (p.running if st == "running" else p.exited).add(svc)
        if st == "running":
            seconds, health = parse_status(status)
            if seconds is not None:
                p.uptime[svc] = seconds
            if health:
                p.health[svc] = health


def inspect_all(projects: list[Project]) -> None:
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(inspect, projects))


# ---------------------------------------------------------------- ports / shared infra

def port_busy(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def port_owners() -> dict[int, str]:
    """Published ports of all containers -> compose project or container name."""
    out = run(["docker", "ps", "--format",
               '{{.Label "com.docker.compose.project"}}|{{.Names}}|{{.Ports}}']).stdout
    owners: dict[int, str] = {}
    for line in out.splitlines():
        proj, name, ports = line.split("|", 2)
        for chunk in ports.split(","):
            if "->" in chunk:
                host = chunk.split("->")[0].rsplit(":", 1)[-1]
                for part in host.split("-") if host.count("-") == 1 else [host]:
                    if part.isdigit():
                        owners[int(part)] = proj or name
    return owners


def port_conflicts(p: Project) -> list[str]:
    owners = port_owners()
    conflicts = []
    for port in p.ports:
        owner = owners.get(port)
        if owner == p.compose_name:
            continue
        if owner:
            conflicts.append(tr("{port} is taken by container/stack «{owner}»", port=port, owner=owner))
        elif port_busy(port):
            conflicts.append(tr("{port} is taken by a host process (ss -ltnp 'sport = :{port}')", port=port))
    return conflicts


def shared_ports(compose: Path | None) -> list[tuple[str, list[int]]]:
    """Published ports of the shared infrastructure as (owner, ports) pairs for port_clashes."""
    if not compose:
        return []
    cfg = run(["docker", "compose", "-f", str(compose), "config", "--format", "json"])
    if cfg.returncode != 0:
        return []
    return [(tr("shared/{service}", service=name),
             [int(p["published"]) for p in svc.get("ports") or [] if p.get("published")])
            for name, svc in (json.loads(cfg.stdout).get("services") or {}).items()]


def port_clashes(owners: list[tuple[str, list[int]]]) -> dict[int, list[str]]:
    """Published ports claimed by more than one owner (a project or a shared service). The host IP is
    ignored on purpose: 127.0.0.1:8000 and 0.0.0.0:8000 still collide."""
    seen: dict[int, list[str]] = {}
    for owner, ports in owners:
        for port in sorted(set(ports)):
            seen.setdefault(port, []).append(owner)
    return {port: who for port, who in sorted(seen.items()) if len(who) > 1}


def unlisted_projects(projects: list[Project]) -> list[Project]:
    """Stacks in projects_dir that an explicit `projects:` list leaves out. They can still be started
    by hand and collide with listed ones, so doctor checks their ports and compose names too."""
    if CFG.projects is None:
        return []
    known = {p.compose.resolve() for p in projects}
    return [p for p in discover(CFG) if p.compose.resolve() not in known]


def contract_networks() -> list[str]:
    return list(dict.fromkeys([CFG.shared_network, *CFG.legacy_networks]))


def contract_aliases(services: list[str]) -> dict[str, str]:
    """Standard host -> shared service: services already named like a standard host, then shared.aliases."""
    aliases = {s: s for s in services if s in STANDARD_HOSTS}
    aliases.update({h: s for h, s in CFG.shared_aliases.items() if s in services})
    return aliases


def contract_plan(networks: list[str], existing: set[str], attached: dict[str, dict[str, dict[str, set[str]]]],
                  aliases: dict[str, str]) -> list[tuple]:
    """Steps that put every running shared service on every standard network under its standard names.
    attached: service -> network -> {"aliases": set by whoever connected it, "names": all its DNS names}.
    A service already on a network without a needed name is reconnected keeping its old aliases
    (compose gives the service name as one), because docker cannot add an alias in place."""
    plan: list[tuple] = [("create", net) for net in networks if net not in existing]
    for svc in sorted(attached):
        wanted = {h for h, s in aliases.items() if s == svc}
        for net in networks:
            have = attached[svc].get(net)
            if have is None:
                plan.append(("connect", svc, net, sorted(wanted)))
            elif not wanted <= have["names"]:
                plan.append(("reconnect", svc, net, sorted(wanted | have["aliases"])))
    return plan


def shared_container_ids() -> dict[str, str]:
    """Running shared services -> container id."""
    ids = {}
    for svc in CFG.shared_containers:
        if CFG.shared_compose:
            cmd = ["docker", "compose", "-f", str(CFG.shared_compose), "ps", "-q", "--status", "running", svc]
        else:
            cmd = ["docker", "ps", "-q", "--filter", f"name=^{re.escape(svc)}$"]
        out = run(cmd).stdout.split()
        if out:
            ids[svc] = out[0]
    return ids


def network_aliases(attached: dict[str, dict[str, dict[str, set[str]]]], network: str) -> dict[str, str]:
    """Standard host -> service, from the aliases the services already have on the standard network
    (the shared compose gives them, e.g. mariadb: aliases [mysql])."""
    return {a: svc for svc, nets in attached.items()
            for a in sorted(nets.get(network, {}).get("aliases", set())) if a in STANDARD_HOSTS}


def contract_state() -> tuple[dict[str, str], list[tuple], dict[str, str]]:
    """(running shared services -> container id, steps still missing on this machine,
    standard host -> service as this machine answers it)."""
    ids = shared_container_ids()
    if not ids:
        return ids, [], contract_aliases(CFG.shared_containers)
    existing = set(run(["docker", "network", "ls", "--format", "{{.Name}}"]).stdout.split())
    attached = {}
    for svc, cid in ids.items():
        out = run(["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", cid]).stdout
        nets = json.loads(out or "null") or {}
        attached[svc] = {net: {"aliases": set(v.get("Aliases") or []),
                               "names": set(v.get("Aliases") or []) | set(v.get("DNSNames") or [])}
                         for net, v in nets.items()}
    aliases = {**network_aliases(attached, CFG.shared_network), **contract_aliases(list(ids))}
    return ids, contract_plan(contract_networks(), existing, attached, aliases), aliases


def plan_text(step: tuple) -> str:
    if step[0] == "create":
        return tr("network {net} does not exist", net=step[1])
    _, svc, net, names = step
    return tr("{service} is not on {net} as {names}", service=svc, net=net, names=", ".join(names) or svc)


def done_text(step: tuple) -> str:
    if step[0] == "create":
        return tr("created the network {net}", net=step[1])
    _, svc, net, names = step
    return tr("{service} is on {net} as {names}", service=svc, net=net, names=", ".join(names) or svc)


def apply_contract() -> list[str]:
    """Bring this machine to the standard; returns what failed. Runs before every up, so the names
    come back after the shared containers are recreated."""
    ids, plan, _ = contract_state()
    errors = []
    for step in plan:
        if step[0] == "create":
            cmds = [["docker", "network", "create", step[1]]]
        else:
            kind, svc, net, names = step
            cmds = [["docker", "network", "disconnect", net, ids[svc]]] if kind == "reconnect" else []
            cmds.append(["docker", "network", "connect", *[a for n in names for a in ("--alias", n)], net, ids[svc]])
        for cmd in cmds:
            res = run(cmd)
            if res.returncode != 0:
                errors.append(f"{plan_text(step)}: {(res.stderr.strip().splitlines() or [''])[-1]}")
                break
        else:
            console.print("[dim]" + tr("Shared infrastructure: {what}", what=done_text(step)) + "[/]")
    return errors


def update_shared_block(text: str, values: dict) -> str:
    """config.yml text with these keys set in the top-level `shared:` block; comments and everything
    else stay as they are. Values are written as JSON, which is valid YAML and never re-typed
    (a network called `on` stays a string)."""
    lines = text.splitlines()
    new = [f"  {k}: {json.dumps(v, ensure_ascii=False)}" for k, v in values.items()]
    start = next((i for i, line in enumerate(lines) if re.match(r"shared:", line)), None)
    if start is None:
        return text.rstrip("\n") + "\n\nshared:\n" + "\n".join(new) + "\n"
    if not re.fullmatch(r"shared:\s*(#.*)?", lines[start]):
        raise ValueError("shared: is written in flow style")
    last, i = start, start + 1
    while i < len(lines) and (not lines[i].strip() or lines[i][0] in " \t#"):
        if lines[i].strip() and lines[i][0] in " \t" and not lines[i].lstrip().startswith("#"):
            last = i
        i += 1
    body, i = [], start + 1
    while i <= last:
        line = lines[i]
        m = re.match(r"(\s+)([\w-]+):", line)
        if m and m.group(2) in values:   # drop the key and its nested lines
            indent = len(m.group(1))
            i += 1
            while i <= last and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
                i += 1
            continue
        body.append(line)
        i += 1
    return "\n".join(lines[:start + 1] + body + new + lines[last + 1:]) + "\n"


def shared_status() -> dict[str, bool]:
    """Shared infra services -> running or not. With a compose file, look at that compose's services
    (the container name may differ); without one, at container names."""
    if not CFG.shared_containers:
        return {}
    if CFG.shared_compose:
        out = run(["docker", "compose", "-f", str(CFG.shared_compose), "ps",
                   "--status", "running", "--services"]).stdout.split()
    else:
        out = run(["docker", "ps", "--format", "{{.Names}}"]).stdout.split()
    return {c: c in out for c in CFG.shared_containers}


# ---------------------------------------------------------------- actions

def open_url(url: str) -> None:
    explorer = Path("/mnt/c/Windows/explorer.exe")
    if shutil.which("wslview"):
        cmd = ["wslview", url]
    elif explorer.exists():
        cmd = [str(explorer), url]       # explorer.exe always exits with 1, so the code is not checked
    elif sys.platform == "darwin":
        cmd = ["open", url]
    else:
        cmd = ["xdg-open", url]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd="/")
    console.print(f"[green]→[/] {url}")


def stream(cmd: list[str], cwd: Path | None = None) -> int:
    console.print(f"[dim]$ {' '.join(cmd)}[/]")
    try:
        return subprocess.call(cmd, cwd=cwd)
    except KeyboardInterrupt:
        return 130


def ensure_shared() -> bool:
    # Networks first: the shared compose declares devmenu-shared as external, so it must exist before
    # that compose starts.
    if CFG.shared_containers:
        existing = set(run(["docker", "network", "ls", "--format", "{{.Name}}"]).stdout.split())
        for net in contract_networks():
            if net not in existing and run(["docker", "network", "create", net]).returncode == 0:
                console.print("[dim]" + tr("Shared infrastructure: {what}", what=done_text(("create", net))) + "[/]")
    ok = start_shared()
    if ok:
        for err in apply_contract():
            console.print("[yellow]" + tr("Shared infrastructure: {err}", err=err) + "[/]")
    return ok


def start_shared() -> bool:
    missing = [c for c, ok in shared_status().items() if not ok]
    if not missing:
        return True
    console.print("[yellow]" + tr("Shared infrastructure is not running: {names}", names=", ".join(missing)) + "[/]")
    if not CFG.shared_compose:
        return confirm(tr("Start the stack anyway?"), default=False)
    if confirm(tr("Start it from {path}?", path=CFG.shared_compose), default=True):
        stream(["docker", "compose", "-f", str(CFG.shared_compose), "up", "-d", *missing])
        return all(shared_status().values())
    return False


def up(p: Project, bots: bool = False, build: bool = False, tunnel: bool = True) -> None:
    if not ensure_shared():
        return
    conflicts = port_conflicts(p)
    if conflicts:
        console.print("[red]" + tr("Port conflict:") + "[/]")
        for c in conflicts:
            console.print(f"  • {c}")
        console.print("[dim]" + tr("Ports are overridden in {path}/.env", path=p.compose.parent) + "[/]")
        if not confirm(tr("Start anyway?"), default=False):
            return
    services = p.services + (p.bot_services if bots else [])
    base = ["docker", "compose", "-f", str(p.compose)] + (["--profile", "bot"] if bots else [])
    # Rebuild only what had its dependencies/Dockerfile changed (git pull brought a new package and
    # the old image dies on import). An unconditional --build is no good: it breaks when an external
    # artifact downloaded during the build changes; then we start on the old image instead.
    stale = {s: build_fingerprint(p.builds[s]) for s in services if s in p.builds} if build \
        else stale_builds(p, services)
    if stale:
        reason = tr("forced") if build else tr("dependencies/Dockerfile changed")
        console.print("[yellow]" + tr("Rebuilding ({reason}): {services}", reason=reason,
                                      services=", ".join(stale)) + "[/]")
        if stream(base + ["build", *stale]) == 0:
            save_build_state(p, stale)
        else:
            console.print("[red]" + tr("Build failed, starting on the previous images") + "[/]")
    # A full up (not a list of services): compose then also recreates the dependents with
    # network_mode: service:X; otherwise they stay in the deleted container's network namespace
    # (the port silently stops answering).
    if stream(base + ["up", "-d", "--remove-orphans"]) != 0:
        return
    # A stack with a webhook bot is useless without the tunnel (we are behind NAT), so start it with
    # the stack. A running one is left alone: restarting it would change the URL and call setWebhook
    # on every "Apply changes".
    if tunnel and p.webhooks and tunnel_url(p) is None:
        refresh_state(p)
        tunnel_start(p, auto=True)


def build_inputs(build: dict) -> list[Path]:
    """The Dockerfile and git-tracked dependency files in the build context."""
    ctx = Path(build.get("context", "."))
    files: set[Path] = set()
    if not build.get("dockerfile_inline"):
        files.add(ctx / build.get("dockerfile", "Dockerfile"))
    ls = run(["git", "-C", str(ctx), "ls-files", "-z", "--", *[f":(glob)**/{g}" for g in BUILD_INPUTS]])
    if ls.returncode == 0:
        files |= {ctx / name for name in ls.stdout.split("\0") if name and "node_modules/" not in name}
    return sorted(files)


def build_fingerprint(build: dict) -> str:
    """Hash of the build section and its input files."""
    h = hashlib.sha256(json.dumps(build, sort_keys=True).encode())
    ctx = Path(build.get("context", "."))
    for path in build_inputs(build):
        if path.is_file():
            h.update(str(path.relative_to(ctx) if path.is_relative_to(ctx) else path).encode())
            h.update(path.read_bytes())
    return h.hexdigest()


def load_build_state() -> dict:
    try:
        return json.loads(BUILD_STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_build_state(p: Project, prints: dict[str, str]) -> None:
    state = load_build_state()
    state.setdefault(p.compose_name, {}).update(prints)
    BUILD_STATE.parent.mkdir(parents=True, exist_ok=True)
    BUILD_STATE.write_text(json.dumps(state, indent=2, sort_keys=True))


def image_created(image: str) -> float | None:
    out = run(["docker", "image", "inspect", "--format", "{{.Created}}", image])
    if out.returncode != 0:
        return None
    from datetime import datetime
    stamp = out.stdout.strip()
    # Docker gives nanoseconds and a Z; fromisoformat understands microseconds at most.
    head, _, frac = stamp.rstrip("Z").partition(".")
    return datetime.fromisoformat(f"{head}.{(frac + '000000')[:6]}+00:00").timestamp()


def stale_builds(p: Project, services: list[str]) -> dict[str, str]:
    """Services whose dependencies/Dockerfile changed since the last build through devmenu.

    No record for the service yet (devmenu's first run for the project): compare the input files
    with the existing image's date. Newer than the image means rebuild; otherwise adopt the image
    as is and remember the fingerprint. Without this the first up rebuilt everything, including
    images that download artifacts from slow external servers for half an hour.
    """
    known = load_build_state().get(p.compose_name, {})
    stale, adopted = {}, {}
    for s in services:
        if s not in p.builds:
            continue
        fp = build_fingerprint(p.builds[s])
        if known.get(s) == fp:
            continue
        created = None if s in known else image_created(p.images[s])
        inputs = build_inputs(p.builds[s]) + ([p.compose] if p.builds[s].get("dockerfile_inline") else [])
        newest = max((f.stat().st_mtime for f in inputs if f.is_file()), default=0)
        if created is not None and newest <= created:
            adopted[s] = fp
        else:
            stale[s] = fp
    if adopted:
        save_build_state(p, adopted)
    return stale


def down(p: Project) -> None:
    stream(p.dc("down", "--remove-orphans", profiles=True))
    # The tunnel lives and dies with the stack. The webhook is not deleted: the next up overwrites it,
    # and until then Telegram queues the updates instead of losing them.
    if p.webhooks and tunnel_url(p) is not None:
        stream(tunnel_cmd(p, "down"))


# ---------------------------------------------------------------- webhook tunnel

# The tunnel is a separate compose project, devmenu-tunnel-<stack>:
#   cloudflared → gate (nginx) → the stack's published host ports.
# cloudflared runs either a quick tunnel (*.trycloudflare.com, no account, a new URL on every start)
# or, with `tunnel:` in the config, a named tunnel with a fixed hostname.
# The files are generated in TUNNEL_DIR instead of living next to the script: `uv tool install`
# packages only devmenu.py. restart: "no" on purpose: after a restart a quick tunnel gets a new URL
# and the webhook would silently point nowhere; better to have the tunnel visibly down.
NAMED_LABEL = "devmenu.tunnel.hostname"


def tunnel_compose_yml(hostname: str | None) -> str:
    if hostname:
        # The token comes from the environment of `docker compose up`, never from a file on disk.
        cloudflared = f"""\
    command: tunnel --no-autoupdate run
    environment: [TUNNEL_TOKEN]
    labels: {{{NAMED_LABEL}: "{hostname}"}}"""
    else:
        cloudflared = "    command: tunnel --no-autoupdate --url http://gate:80"
    return f"""\
# Generated by devmenu, do not edit.
services:
  gate:
    image: nginx:1.30-alpine
    volumes: ["./nginx.conf:/etc/nginx/conf.d/default.conf:ro"]
    extra_hosts: ["host.docker.internal:host-gateway"]
    restart: "no"
  cloudflared:
    image: cloudflare/cloudflared:2025.8.1
{cloudflared}
    depends_on: [gate]
    restart: "no"
"""


def tunnel_dir(p: Project) -> Path:
    d = TUNNEL_DIR / p.compose_name
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    compose = d / "docker-compose.yml"
    text = tunnel_compose_yml(CFG.tunnel_hostname)
    if not compose.exists() or compose.read_text() != text:
        compose.write_text(text)
    return d


def tunnel_token() -> str:
    """Token of the named tunnel: $DEVMENU_TUNNEL_TOKEN, then tunnel.token_file."""
    token = os.environ.get("DEVMENU_TUNNEL_TOKEN", "")
    if not token and CFG.tunnel_token_file:
        try:
            token = CFG.tunnel_token_file.read_text()
        except OSError:
            return ""
    return token.strip()


def nginx_conf(hooks: list[tuple[Webhook, str]]) -> str:
    """The gate lets through ONLY POST to a webhook path with that bot's
    X-Telegram-Bot-Api-Secret-Token; everything else gets 403/404. Without it the project's whole
    local admin would be exposed to the internet. Paths and secrets are checked by regexes
    (parse_webhook, secrets.token_urlsafe), so only safe characters reach the nginx config."""
    locations = "".join(f"""
    location = {w.path} {{
        if ($http_x_telegram_bot_api_secret_token != "{secret}") {{
            return 403;
        }}
        limit_except POST {{ deny all; }}
        proxy_pass http://host.docker.internal:{w.port};
        # The app is set up for localhost:<port>: let it see the same Host as locally.
        proxy_set_header Host localhost:{w.port};
        proxy_set_header X-Forwarded-Proto https;
    }}
""" for w, secret in hooks)
    return f"""\
# Generated by devmenu, do not edit.
server {{
    listen 80 default_server;
    server_tokens off;
    client_max_body_size 2m;
{locations}
    location / {{
        return 404;
    }}
}}
"""


def tunnel_cmd(p: Project, *args: str) -> list[str]:
    return ["docker", "compose", "-f", str(tunnel_dir(p) / "docker-compose.yml"),
            "-p", f"devmenu-tunnel-{p.compose_name}", *args]


def tunnel_url(p: Project) -> str | None:
    """The tunnel's public URL if cloudflared is running (None otherwise, "" while it has no URL yet)."""
    ps = run(tunnel_cmd(p, "ps", "--status", "running", "-q", "cloudflared"))
    cid = ps.stdout.strip()
    if not cid:
        return None
    # How it was started matters, not the current config: the label is set only for a named tunnel.
    named = run(["docker", "inspect", "--format", f'{{{{index .Config.Labels "{NAMED_LABEL}"}}}}', cid]).stdout.strip()
    if named:
        return f"https://{named}"
    logs = run(tunnel_cmd(p, "logs", "--no-log-prefix", "cloudflared"))
    found = TUNNEL_URL_RE.findall(logs.stdout + logs.stderr)
    return found[-1] if found else ""


def is_tunnel_url(url: str) -> bool:
    """Does a webhook URL point to a devmenu tunnel (quick or our named hostname)?"""
    if TUNNEL_URL_RE.match(url):
        return True
    return bool(CFG.tunnel_hostname) and url.startswith(f"https://{CFG.tunnel_hostname}/")


def named_tunnel_owner(p: Project) -> str:
    """Compose project of another stack that holds the named tunnel now (one hostname, one gate)."""
    out = run(["docker", "ps", "--filter", f"label={NAMED_LABEL}",
               "--format", '{{.Label "com.docker.compose.project"}}']).stdout.split()
    return next((o for o in out if o != f"devmenu-tunnel-{p.compose_name}"), "")


def tg(token: str, method: str, **params) -> dict:
    """Bot API call. Errors raise with Telegram's description; the token never gets into the text."""
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                 data=json.dumps(params).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)["result"]
    except urllib.error.HTTPError as e:
        try:
            desc = json.load(e).get("description", "")
        except ValueError:
            desc = ""
        raise RuntimeError(f"{method}: HTTP {e.code} {desc}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise RuntimeError(f"{method}: {getattr(e, 'reason', e)}") from None


def wait_tunnel(url: str) -> bool:
    """Wait until the gate answers 404 on / through the tunnel. A fresh *.trycloudflare.com does not
    resolve for the first seconds, and a named tunnel answers 502/530 from Cloudflare until
    cloudflared connects: only the gate's 404 means the whole chain works."""
    for _i in range(30):
        try:
            urllib.request.urlopen(url + "/", timeout=5)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return True
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(2)
    return False


def tunnel_start(p: Project, auto: bool = False) -> None:
    """auto: called from up; confirmation is asked only if a bot's webhook is foreign."""
    hostname = CFG.tunnel_hostname
    token = tunnel_token() if hostname else ""
    if hostname and not token:
        console.print("[red]" + tr("Named tunnel {host}: no token (DEVMENU_TUNNEL_TOKEN or tunnel.token_file)",
                                   host=hostname) + "[/]")
        return
    if hostname and (owner := named_tunnel_owner(p)):
        console.print("[red]" + tr("Named tunnel {host} is used by {owner}: stop that tunnel first",
                                   host=hostname, owner=owner) + "[/]")
        return
    ready: list[Webhook] = []
    foreign = False
    for w in p.webhooks:
        if not w.token:
            color = "yellow" if auto else "red"
            console.print(f"[{color}]" + tr("Webhook tunnel not started: {var} of service {service} is empty",
                                            var=w.token_var, service=w.service)
                          + "[/] — " + tr("put the token into the stack's env file"))
            continue
        if w.service not in p.running:
            console.print("[yellow]" + tr("Service {service} is not running: the tunnel will start, but the webhook will fail",
                                          service=w.service) + "[/]")
        try:
            me = tg(w.token, "getMe")
            info = tg(w.token, "getWebhookInfo")
        except RuntimeError as e:
            console.print(f"[red]{w.service}: {e}[/]")
            continue
        current = info.get("url", "")
        # A bot has one webhook: if this is a production bot, setWebhook takes production down.
        # Show explicitly what is being replaced.
        console.print(tr("Bot: [bold]@{name}[/]   current webhook: {url}", name=me.get("username"),
                         url=current or "[dim]" + tr("not set") + "[/]"))
        if current and not is_tunnel_url(current):
            foreign = True
            console.print("[red]" + tr("The webhook does not point to a devmenu tunnel. This may be a production bot!") + "[/]")
        ready.append(w)
    if not ready:
        return
    if (foreign or not auto) and not confirm(
            tr("Start the tunnel and switch the webhook to it?"), default=not foreign):
        return
    hooks = [(w, w.secret or secrets.token_urlsafe(32)) for w in ready]
    conf = tunnel_dir(p) / "nginx.conf"
    conf.touch()
    conf.chmod(0o600)                 # the file holds the secrets: owner only
    conf.write_text(nginx_conf(hooks))
    # --force-recreate: nginx must pick up the new secrets and a quick tunnel must get a fresh URL.
    cmd = tunnel_cmd(p, "up", "-d", "--force-recreate")
    console.print(f"[dim]$ {' '.join(cmd)}[/]")
    if subprocess.call(cmd, env={**os.environ, "TUNNEL_TOKEN": token} if token else None) != 0:
        return
    url = None
    for _i in range(40):
        url = tunnel_url(p)
        if url:
            break
        time.sleep(1)
    if not url:
        console.print("[red]" + tr("cloudflared gave no URL within 40 s") + "[/] — " + tr("see the logs:")
                      + " " + " ".join(tunnel_cmd(p, "logs")))
        return
    console.print("[dim]" + tr("Waiting for the tunnel to come up…") + "[/]")
    if not wait_tunnel(url) and hostname:
        console.print("[yellow]" + tr("{url} does not answer through the gate: check that the hostname routes to http://gate:80 in Cloudflare",
                                      url=url) + "[/]")
    # Retry anyway: Telegram's DNS may lag behind ours ("bad webhook: Failed to resolve host").
    for w, secret in hooks:
        hook = url + w.path
        for attempt in range(6):
            try:
                tg(w.token, "setWebhook", url=hook, secret_token=secret)
                console.print(f"[green]Webhook → {hook}[/]")
                break
            except RuntimeError as e:
                if attempt == 5:
                    console.print(f"[red]{e}[/] — " + tr("the tunnel is left running, try the menu item again"))
                    break
                console.print("[yellow]" + tr("{err}, retrying in 5 s", err=e) + "[/]")
                time.sleep(5)
    console.print("[dim]" + tr("Only POST with the secret from setWebhook gets through. A webhook set outside devmenu (e.g. in the project's admin) gets 403: restart the tunnel.") + "[/]")


def tunnel_stop(p: Project) -> None:
    stream(tunnel_cmd(p, "down"))
    with_token = [w for w in p.webhooks if w.token]
    if not with_token or not confirm(
            tr("Delete the bot's webhook (otherwise Telegram keeps piling up delivery errors)?"), default=True):
        return
    for w in with_token:
        try:
            info = tg(w.token, "getWebhookInfo")
            if is_tunnel_url(info.get("url", "")):
                tg(w.token, "deleteWebhook")
                console.print("[green]" + tr("webhook deleted") + f"[/] ({w.service})")
            else:
                console.print("[yellow]" + tr("the webhook no longer points to a tunnel ({url}), leaving it alone",
                                              url=info.get("url") or tr("not set")) + "[/]")
        except RuntimeError as e:
            console.print(f"[red]{w.service}: {e}[/]")


def pick_service(p: Project, prompt: str, allow_all: bool = False) -> str | None:
    names = sorted(p.services + p.bot_services)
    choices = [questionary.Choice(f"{'●' if s in p.running else '○'} {s}", s) for s in names]
    if allow_all:
        choices.insert(0, questionary.Choice(tr("all services"), ""))
    return questionary.select(prompt, choices=choices + [questionary.Choice(tr("← back"), None)]).ask()


# ---------------------------------------------------------------- UI

def state_view(state: str) -> str:
    return {
        "up": "[green]● " + tr("up") + "[/]",
        "partial": "[yellow]◐ " + tr("partial") + "[/]",
        "down": "[dim]○ " + tr("stopped") + "[/]",
        "error": "[red]✗ " + tr("error") + "[/]",
        "missing": "[dim]— " + tr("no stack") + "[/]",
    }[state]


def short_duration(seconds: int) -> str:
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return tr("{n}" + unit, n=seconds // size)
    return tr("{n}s", n=seconds)


def health_view(p: Project) -> str:
    """Empty when every healthcheck passes (or there are none): the table shows only problems."""
    bad = sorted(s for s, h in p.health.items() if h == "unhealthy")
    starting = sorted(s for s, h in p.health.items() if h == "starting")
    if bad:
        return "[red]" + tr("unhealthy: {services}", services=", ".join(bad)) + "[/]"
    if starting:
        return "[yellow]" + tr("starting: {services}", services=", ".join(starting)) + "[/]"
    return ""


def uptime_view(p: Project) -> str:
    """The youngest running service: shows when the stack last changed (a restart, a crash loop)."""
    ages = [p.uptime[s] for s in p.services + p.bot_services if s in p.uptime]
    return short_duration(min(ages)) if ages else ""


STATE_ICON = {"up": "●", "partial": "◐", "down": "○", "error": "✗", "missing": "—"}


SHORT_TITLE_MAX = 14
SAFE_URL_RE = re.compile(r"https?://[^\s\x00-\x1f\x7f]+")


def short_titles(links: list[Link]) -> list[str]:
    """Short captions for the table: no brackets, long ones cut to the first word, no duplicates.

    "Back-office full (SaaS, …)" → "Back-office full" (when the first word is taken by a neighbour),
    "Status BFF → API" → "Status". The full titles are in the project menu.
    """
    fulls = [re.sub(r"\s*\(.*?\)", "", link.title).strip() or link.title for link in links]
    out: list[str] = []
    for i, full in enumerate(fulls):
        short = full if len(full) <= SHORT_TITLE_MAX else full.split()[0]
        # Taken by an earlier caption, or equal to a later title that will stay as is: keep it full.
        taken = short in out or (short != full and short in fulls[i + 1:])
        out.append(full if taken else short)
    return out


def links_cell(p: Project) -> Text:
    """The project's links as terminal hyperlinks (OSC 8): a click opens them without entering the project.

    Text, not markup: titles may contain "[", and a URL with control characters is not allowed into
    the escape sequence. When the stack is down the links are dim but still clickable.
    """
    cell = Text()
    for link, title in zip(p.links, short_titles(p.links), strict=True):
        if not SAFE_URL_RE.fullmatch(link.url):
            continue
        if cell:
            cell.append(" · ", style="dim")
        cell.append(title, style=Style(link=link.url, underline=True,
                                       dim=p.state not in ("up", "partial")))
    return cell or Text(", ".join(map(str, p.ports)), style="dim")


def print_overview(projects: list[Project]) -> None:
    infra = shared_status()
    infra_txt = "  ".join(f"[{'green' if ok else 'red'}]{n}[/]" for n, ok in infra.items())
    if not projects:
        console.print(tr("[yellow]No projects found[/] in {dir} (looking for */{compose}). Settings: {config}",
                         dir=CFG.projects_dir, compose=CFG.compose_path, config=CONFIG))
    table = Table(title=tr("Local stacks"), title_justify="left",
                  caption=tr("shared infra: {infra}", infra=infra_txt) if infra else None,
                  caption_justify="left", show_lines=False)
    table.add_column(tr("Project"))
    table.add_column(tr("State"))
    table.add_column(tr("Services"), justify="right")
    table.add_column(tr("Uptime"), justify="right")
    table.add_column(tr("Links (click)"))
    for p in projects:
        if p.error:
            detail = ("[dim]" + tr("missing {path}", path=p.compose.relative_to(p.root)) + "[/]"
                      if p.error == "missing" else f"[red]{p.error}[/]")
            table.add_row(p.name, state_view(p.state), "", "", detail)
            continue
        n_up = len([s for s in p.services if s in p.running])
        svc = f"{n_up}/{len(p.services)}"
        if p.bot_services:
            svc += tr(" +bot {up}/{total}", up=len(p.running & set(p.bot_services)), total=len(p.bot_services))
        health = health_view(p)
        table.add_row(p.name, state_view(p.state) + (f"\n{health}" if health else ""), svc,
                      uptime_view(p), links_cell(p))
    console.print(table)


def print_project(p: Project) -> None:
    console.rule(f"[bold]{p.name}[/] — {state_view(p.state)}")
    console.print(f"[dim]{p.compose}[/]")
    for warning in p.warnings:
        console.print(f"[yellow]! {warning}[/]")
    for s in sorted(p.services + p.bot_services):
        mark = "[green]●[/]" if s in p.running else ("[red]✗[/]" if s in p.exited else "[dim]○[/]")
        if p.health.get(s) == "unhealthy":
            mark = "[red]●[/]"
        elif p.health.get(s) == "starting":
            mark = "[yellow]●[/]"
        extra = [short_duration(p.uptime[s])] if s in p.uptime else []
        if s in p.health:
            extra.append({"healthy": tr("healthy"), "unhealthy": "[red]" + tr("unhealthy") + "[/]",
                          "starting": "[yellow]" + tr("starting") + "[/]"}[p.health[s]])
        if s in p.bot_services:
            extra.append(tr("(profile bot)"))
        console.print(f"  {mark} {s}" + (f"  [dim]{' · '.join(extra)}[/]" if extra else ""), highlight=False)


def project_error(p: Project) -> str:
    return tr("missing {path}", path=p.compose) if p.error == "missing" else p.error


def menu_choices(p: Project) -> list:
    """Items of the project menu (also used by scripts/screenshots.py)."""
    choices: list = []
    if p.state != "up":
        choices.append(questionary.Choice(tr("▶ Start stack"), "up"))
    else:
        # The same up: rebuilds images whose dependencies changed and recreates containers whose
        # compose/.env changed. Needed after git pull on a running stack.
        stale = stale_builds(p, p.services)
        hint = tr(" — rebuild: {services}", services=", ".join(stale)) if stale else ""
        choices.append(questionary.Choice(tr("▶ Apply changes (compose, .env, dependencies){hint}", hint=hint), "up"))
    choices.append(questionary.Choice(tr("⟳ Rebuild images and start"), "rebuild"))
    if p.bot_services:
        choices.append(questionary.Choice(tr("▶ Start stack with bots (profile bot)"), "up_bots"))
    if p.state != "down":
        choices.append(questionary.Choice(tr("■ Stop stack"), "down"))
        choices.append(questionary.Choice(tr("↻ Restart service…"), "restart"))
        choices.append(questionary.Choice(tr("☰ Logs…"), "logs"))
        choices.append(questionary.Choice(tr("⌨ Shell into service…"), "shell"))
    if p.init_script.exists():
        choices.append(questionary.Choice(tr("⚙ Init (databases, vhosts, buckets, seed)"), "init"))
    if p.webhooks:
        turl = tunnel_url(p)
        if turl is None:
            choices.append(questionary.Choice(tr("⇄ Webhook tunnel: start (public HTTPS → bot)"), "tunnel"))
        else:
            choices.append(questionary.Choice(tr("⇄ Webhook tunnel: restart  {url}", url=turl or "…"), "tunnel"))
            choices.append(questionary.Choice(tr("⇄ Webhook tunnel: stop"), "tunnel_stop"))
    if p.links:
        choices.append(questionary.Separator(tr("── links ──")))
        for i, link in enumerate(p.links):
            choices.append(questionary.Choice(f"🌐 {link.title}  {link.url}", f"link:{i}"))
        choices.append(questionary.Choice(tr("🌐 Open all links"), "links_all"))
    choices += [questionary.Separator(), questionary.Choice(tr("← Back"), "back")]
    return choices


def project_menu(p: Project) -> None:
    while True:
        inspect(p)
        print_project(p)
        if p.error:
            console.print(f"[red]{project_error(p)}[/]")
            questionary.press_any_key_to_continue().ask()
            return
        choices = menu_choices(p)

        action = questionary.select(f"{p.name}:", choices=choices).ask()
        if action in (None, "back"):
            return
        if action == "up":
            up(p)
        elif action == "rebuild":
            up(p, build=True)
        elif action == "up_bots":
            up(p, bots=True)
        elif action == "down":
            down(p)
        elif action == "init":
            stream([str(p.init_script)], cwd=p.compose.parent)
        elif action == "tunnel":
            tunnel_start(p)
        elif action == "tunnel_stop":
            tunnel_stop(p)
        elif action == "restart":
            svc = pick_service(p, tr("Which service to restart?"))
            if svc:
                stream(p.dc("restart", svc, profiles=True))
        elif action == "logs":
            svc = pick_service(p, tr("Logs of which service? (Ctrl+C to exit)"), allow_all=True)
            if svc is not None:
                stream(p.dc("logs", "-f", "--tail", "200", *([svc] if svc else []), profiles=True))
        elif action == "shell":
            svc = pick_service(p, tr("Shell into which service?"))
            if svc:
                stream(p.dc("exec", svc, "sh", "-c", "command -v bash >/dev/null && exec bash || exec sh",
                            profiles=True))
        elif action.startswith("link:"):
            open_url(p.links[int(action[5:])].url)
        elif action == "links_all":
            for link in p.links:
                open_url(link.url)


def main_menu() -> None:
    if not CONFIG.exists() and sys.stdin.isatty() and \
            confirm(tr("No settings ({path}). Run the first-time setup (devmenu init)?", path=CONFIG), default=True):
        if init_wizard() != 0:
            return
        os.execv(sys.executable, [sys.executable, __file__])   # re-read the new config
    projects = load_registry()
    while True:
        console.clear()
        inspect_all(projects)
        print_overview(projects)
        choices = [questionary.Choice(f"{STATE_ICON[p.state]} {p.name}", p) for p in projects]
        choices += [questionary.Separator(), questionary.Choice(tr("↻ Refresh"), "refresh"),
                    questionary.Choice(tr("✕ Exit"), "exit")]
        sel = questionary.select(tr("Project:"), choices=choices, use_shortcuts=False).ask()
        if sel in (None, "exit"):
            return
        if sel == "refresh":
            continue
        project_menu(sel)


# ---------------------------------------------------------------- CLI

def init_wizard() -> int:
    """devmenu init: first-time setup. Writes config.yml and offers a link in ~/.local/bin."""
    if not sys.stdin.isatty():
        print(tr("devmenu init is interactive: run it in a terminal"))
        return 2
    console.rule("[bold]devmenu init[/]")
    if CONFIG.exists():
        console.print(tr("{path} already exists: its values are the defaults.", path=CONFIG))
    home = str(Path.home())

    def tilde(p) -> str:
        return str(p).replace(home, "~", 1) if str(p).startswith(home) else str(p)

    # 1. Projects folder
    while True:
        answer = questionary.path(tr("Projects folder:"), default=tilde(CFG.projects_dir),
                                  only_directories=True).ask()
        if answer is None:
            return 130
        projects_dir = Path(os.path.expanduser(answer))
        if projects_dir.is_dir():
            break
        console.print("[red]" + tr("No such folder: {path}", path=projects_dir) + "[/]")
    compose_path = questionary.text(tr("Where the local stack lives inside a project:"), default=CFG.compose_path).ask()
    if compose_path is None:
        return 130

    # 2. Projects: auto-discovery or a fixed list
    found = discover(Config(projects_dir, compose_path, None, None, []))
    console.print(tr("Projects found: {n}", n=len(found))
                  + (f" — {', '.join(p.name for p in found)}" if found else
                     tr(" [yellow](no */{compose}: see “Adding a project” in the README)[/]", compose=compose_path)))
    projects = None
    if found and questionary.select(tr("Project list:"), choices=[
            questionary.Choice(tr("discover on every run (new projects appear by themselves)"), "auto"),
            questionary.Choice(tr("keep the selected ones (order and names can be edited in the config)"), "list"),
    ]).ask() == "list":
        chosen = questionary.checkbox(tr("Which projects to show:"), choices=[
            questionary.Choice(p.name, p, checked=True) for p in found]).ask()
        if chosen is None:
            return 130
        projects = [{"name": p.name, "path": str(p.root.relative_to(projects_dir))} for p in chosen]

    # 3. Shared infrastructure
    shared: dict = {}
    guess = CFG.shared_compose or next((p for p in (Path.home() / "docker-compose.yaml",
                                                    Path.home() / "docker-compose.yml") if p.exists()), None)
    console.print("[dim]" + tr("Shared infrastructure is one compose file with the databases/brokers that all stacks use; devmenu checks it before up and offers to start it.") + "[/]")
    answer = questionary.path(tr("Compose file of the shared infrastructure (empty: none):"),
                              default=tilde(guess) if guess else "").ask()
    if answer is None:
        return 130
    if answer.strip():
        shared_compose = Path(os.path.expanduser(answer.strip()))
        cfg = run(["docker", "compose", "-f", str(shared_compose), "config", "--services"])
        if cfg.returncode != 0:
            console.print("[red]" + tr("Cannot read {path}:", path=shared_compose) + f"[/] {cfg.stderr.strip()[-300:]}")
            return 1
        services = cfg.stdout.split()
        chosen = questionary.checkbox(tr("Which services must be up before up:"), choices=[
            questionary.Choice(s, s, checked=not CFG.shared_containers or s in CFG.shared_containers)
            for s in services]).ask()
        if chosen is None:
            return 130
        shared = {"compose": tilde(shared_compose), "containers": chosen}

    # Port overlaps between the found stacks: only reported, ports live in each project's compose
    inspect_all(found)
    clashes = port_clashes([(p.name, p.ports) for p in found if not p.error]
                           + shared_ports(Path(os.path.expanduser(shared["compose"])) if shared else None))
    if clashes:
        console.print("[yellow]" + tr("Port overlaps (the stacks cannot run at the same time; ports are set in each project's compose / .env):") + "[/]")
        for port, who in clashes.items():
            console.print(tr("  port {port}: {owners}", port=port, owners=", ".join(who)))

    # 4. Write
    data: dict = {"projects_dir": tilde(projects_dir)}
    if compose_path != DEFAULT_COMPOSE:
        data["compose_path"] = compose_path
    if CFG.lang:
        data["lang"] = CFG.lang
    if projects is not None:
        data["projects"] = projects
    if shared:
        data["shared"] = shared
    text = tr("# devmenu settings, written by `devmenu init`. Annotated template: config.example.yml") + "\n" + \
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    console.print(f"\n[bold]{CONFIG}[/]\n{text}")
    if CONFIG.exists():
        if not confirm(tr("Overwrite (the old one is kept as config.yml.bak)?"), default=True):
            return 1
        CONFIG.with_name("config.yml.bak").write_text(CONFIG.read_text())
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(text)
    console.print("[green]" + tr("Saved: {path}", path=CONFIG) + "[/]")

    # 5. The devmenu command in PATH (a git checkout; `uv tool install` already puts it there)
    link = Path.home() / ".local/bin/devmenu"
    me = Path(__file__).resolve()
    if shutil.which("devmenu") is None and not link.exists() and \
            confirm(tr("Create the devmenu command ({link} → {target})?", link=link, target=me), default=True):
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(me)
        in_path = str(link.parent) in os.environ.get("PATH", "").split(":")
        console.print("[green]" + tr("Done") + "[/]" + ("" if in_path else tr(" (add {dir} to PATH)", dir=link.parent)))
    console.print(tr("Next: [bold]devmenu[/] for the menu, [bold]devmenu status[/] for the table."))
    return 0


def missing_env(p: Project) -> list[tuple[Path, Path]]:
    """(.env, .env.example) pairs of a project where the example exists and the .env does not: in the
    project root (the app reads it), and next to the compose file only when compose reports unset
    variables (there .env just overrides defaults and is optional)."""
    pairs = []
    for folder in dict.fromkeys([p.root, *([p.compose.parent] if p.unset_vars else [])]):
        if (folder / ".env.example").is_file() and not (folder / ".env").exists():
            pairs.append((folder / ".env", folder / ".env.example"))
    return pairs


ENV_SAFE_RE = re.compile(r"[A-Za-z0-9_./:@+,=-]*")
SECRET_RE = re.compile(r"PASS|SECRET|TOKEN|KEY", re.I)


def create_env(env: Path, example: Path) -> bool | None:
    """Copy .env.example to .env (0600), asking for every empty value. None: the user cancelled."""
    out = []
    for line in example.read_text().splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_]\w*)=(.*)$", line)
        if m and m.group(2).strip() in ("", "''", '""'):
            ask = questionary.password if SECRET_RE.search(m.group(1)) else questionary.text
            while True:
                value = ask(f"{env}: {m.group(1)} =").ask()
                if value is None:
                    return None
                if "'" not in value or ENV_SAFE_RE.fullmatch(value):
                    break
                console.print("[red]" + tr("A value with a quote ' cannot be written safely: enter it by hand later.") + "[/]")
            line = f"{m.group(1)}={value if ENV_SAFE_RE.fullmatch(value) else repr_env(value)}"
        out.append(line)
    try:
        fd = os.open(env, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(out) + "\n")
    console.print("[green]" + tr("Created {file}: check the values copied from the example.", file=env) + "[/]")
    return True


def repr_env(value: str) -> str:
    return f"'{value}'"     # literal in compose and dotenv parsers; values with ' are refused above


def save_shared(values: dict) -> bool:
    """Write keys of `shared:` into config.yml, keeping its comments; the old file goes to config.yml.bak."""
    text = CONFIG.read_text() if CONFIG.exists() else ""
    by_hand = tr("Cannot edit {path} safely: add these keys under shared: by hand:", path=CONFIG) + \
        "\n" + "\n".join(f"  {k}: {json.dumps(v, ensure_ascii=False)}" for k, v in values.items())
    try:
        new = update_shared_block(text, values)
        old_data, new_data = yaml.safe_load(text) or {}, yaml.safe_load(new) or {}
    except (ValueError, yaml.YAMLError):
        console.print("[red]" + by_hand + "[/]")
        return False
    old_shared, new_shared = old_data.pop("shared", None) or {}, new_data.pop("shared", None) or {}
    if old_data != new_data or new_shared != {**old_shared, **values}:
        console.print("[red]" + by_hand + "[/]")
        return False
    if CONFIG.exists():
        CONFIG.with_name("config.yml.bak").write_text(text)
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(new)
    CFG.shared_aliases = dict(values.get("aliases", CFG.shared_aliases))
    CFG.legacy_networks = list(values.get("legacy_networks", CFG.legacy_networks))
    console.print("[green]" + tr("Saved: {path}", path=CONFIG) + "[/]")
    return True


def fix_wizard(projects: list[Project], env_projects: list[Project]) -> None:
    """doctor --fix: bring this machine to the shared infrastructure standard, asking where it
    cannot guess, and create missing .env files of env_projects. Project files other than .env are
    never touched."""
    if not sys.stdin.isatty():
        print(tr("devmenu doctor --fix is interactive: run it in a terminal"))
        return
    console.rule("[bold]devmenu doctor --fix[/]")
    services = CFG.shared_containers
    if not services:
        console.print(tr("No shared infrastructure in the config: run devmenu init"))
    else:
        aliases, legacy = dict(CFG.shared_aliases), list(CFG.legacy_networks)
        known = {**contract_state()[2], **contract_aliases(services)}
        hosts: dict[str, set[str]] = {}
        nets: dict[str, set[str]] = {}
        for p in projects:
            for _, _, host in p.hosts:
                if host in STANDARD_HOSTS and host not in known:
                    hosts.setdefault(host, set()).add(p.name)
            for net in p.networks:
                if net not in contract_networks() and NAME_RE.fullmatch(net):   # it becomes a docker argument
                    nets.setdefault(net, set()).add(p.name)
        skip = tr("skip")
        for host, who in sorted(hosts.items()):
            answer = questionary.select(tr("{projects} need the host {host}. Which shared service is it?",
                                           projects=", ".join(sorted(who)), host=host),
                                        choices=[*services, skip]).ask()
            if answer is None:
                return
            if answer != skip:
                aliases[host] = answer
        for net, who in sorted(nets.items()):
            if confirm(tr("{projects} use the network {net}, not {std}. Attach the shared infrastructure to {net} as well, until they move?",
                          projects=", ".join(sorted(who)), net=net, std=CFG.shared_network), default=True):
                legacy.append(net)
        if aliases != CFG.shared_aliases or legacy != CFG.legacy_networks:
            save_shared({"aliases": aliases, "legacy_networks": legacy})
        _, plan, _ = contract_state()
        if not shared_container_ids():
            console.print(tr("Shared services are not running: devmenu applies the standard on the next up."))
        elif plan:
            for step in plan:
                console.print(f"  • {plan_text(step)}")
            reconnect = any(step[0] == "reconnect" for step in plan)
            if confirm(tr("Apply? Reconnecting a service drops its open connections for a moment.") if reconnect
                       else tr("Apply?"), default=True):
                for err in apply_contract():
                    console.print("[red]" + tr("Shared infrastructure: {err}", err=err) + "[/]")
    for p in env_projects:
        if p.init_script.exists():
            continue      # its init.sh writes .env itself, with generated secrets: a copy of the example is worse
        for env, example in missing_env(p):
            if confirm(tr("{name}: create {file} from {example}?", name=p.name, file=env, example=example.name),
                       default=True) and create_env(env, example) is None:
                return
    console.print(tr("Done") + ". " + tr("Check again: devmenu doctor"))


def doctor(fix: bool = False) -> int:
    """devmenu doctor: check the environment, the config and every project; exit 1 on failures.
    With fix, then run fix_wizard."""
    failed = 0

    def ok(msg: str) -> None:
        console.print(f"[green]✓[/] {msg}")

    def warn(msg: str) -> None:
        console.print(f"[yellow]![/] {msg}")

    def fail(msg: str) -> None:
        nonlocal failed
        failed += 1
        console.print(f"[red]✗[/] {msg}")

    console.rule("[bold]devmenu doctor[/]")
    # Docker
    if not shutil.which("docker"):
        fail(tr("docker is not in PATH"))
        return 1
    server = run(["docker", "info", "--format", "{{.ServerVersion}}"])
    if server.returncode != 0:
        fail(tr("Docker daemon is not reachable: {err}", err=(server.stderr.strip().splitlines() or [""])[-1]))
        return 1
    ok(tr("Docker {version}", version=server.stdout.strip()))
    compose = run(["docker", "compose", "version", "--short"])
    if compose.returncode != 0:
        fail(tr("docker compose (v2 plugin) is missing"))
        return 1
    ok(tr("Docker Compose {version}", version=compose.stdout.strip()))

    # Config
    if CONFIG.exists():
        ok(tr("Config: {path}", path=CONFIG))
    else:
        warn(tr("No config {path}: using defaults (run devmenu init)", path=CONFIG))
    if not CFG.projects_dir.is_dir():
        fail(tr("Projects folder does not exist: {path}", path=CFG.projects_dir))
    if CFG.shared_compose:
        services = run(["docker", "compose", "-f", str(CFG.shared_compose), "config", "--services"])
        if services.returncode != 0:
            fail(tr("Cannot read {path}:", path=CFG.shared_compose) + " " + services.stderr.strip()[-200:])
        else:
            unknown = [c for c in CFG.shared_containers if c not in services.stdout.split()]
            if unknown:
                fail(tr("shared.containers not found in {path}: {names}", path=CFG.shared_compose, names=", ".join(unknown)))
            else:
                ok(tr("Shared infrastructure: {path}", path=CFG.shared_compose))
            conf = run(["docker", "compose", "-f", str(CFG.shared_compose), "config", "--format", "json"])
            nets = (json.loads(conf.stdout).get("networks") or {}) if conf.returncode == 0 else {}
            if any((n or {}).get("name") == CFG.shared_network and not (n or {}).get("external") for n in nets.values()):
                warn(tr("{path}: declare the network {net} as external: true, or compose and devmenu will both try to own it",
                        path=CFG.shared_compose, net=CFG.shared_network))
    for name, running in shared_status().items():
        if not running:
            warn(tr("Shared service {name} is not running", name=name))
    ids, plan, live_aliases = contract_state() if CFG.shared_containers else ({}, [], {})
    for step in plan:
        warn(tr("Standard: {what} (fixed by devmenu doctor --fix or by the next up)", what=plan_text(step)))
    if ids and not plan:
        ok(tr("Standard: shared services are on {nets} under their standard names", nets=", ".join(contract_networks())))
    if CFG.tunnel_hostname:
        if tunnel_token():
            ok(tr("Named tunnel: {host}", host=CFG.tunnel_hostname))
        else:
            fail(tr("Named tunnel {host}: no token (DEVMENU_TUNNEL_TOKEN or tunnel.token_file)", host=CFG.tunnel_hostname))

    # Projects
    projects = load_registry()
    if not projects:
        warn(tr("No projects found in {dir} (looking for */{compose})", dir=CFG.projects_dir, compose=CFG.compose_path))
    inspect_all(projects)
    networks = set(run(["docker", "network", "ls", "--format", "{{.Name}}"]).stdout.split())
    names: dict[str, str] = {}
    for p in projects:
        if p.error:
            fail(f"{p.name}: {project_error(p)}")
            continue
        problems = 0
        if p.compose_name == p.compose.parent.name:
            warn(tr("{name}: no `name:` in the compose file, the project is named after its folder ({folder})",
                    name=p.name, folder=p.compose_name))
            problems += 1
        if p.compose_name in names:
            fail(tr("{name}: compose name {compose} is also used by {other}", name=p.name,
                    compose=p.compose_name, other=names[p.compose_name]))
            problems += 1
        names.setdefault(p.compose_name, p.name)
        for net in p.networks:
            if net != CFG.shared_network:
                warn(tr("{name}: network {net} is not the standard {std}", name=p.name, net=net, std=CFG.shared_network))
                problems += 1
                if net not in networks and net not in contract_networks():
                    fail(tr("{name}: external network {net} does not exist (docker network create {net})",
                            name=p.name, net=net))
        known = {**live_aliases, **contract_aliases(CFG.shared_containers)}
        for svc, var, host in p.hosts:
            if is_ip(host):
                warn(tr("{name}: {service} {var} is the address {host}: it exists on one machine only, use a host name",
                        name=p.name, service=svc, var=var, host=host))
                problems += 1
            elif host in STANDARD_HOSTS and host not in known:
                warn(tr("{name}: {service} needs the host {host} ({var}), no shared service answers to it",
                        name=p.name, service=svc, host=host, var=var))
                problems += 1
            elif host not in STANDARD_HOSTS and host not in known:
                warn(tr("{name}: {service} {var} points at {host}, not a standard host ({hosts})",
                        name=p.name, service=svc, var=var, host=host, hosts=", ".join(STANDARD_HOSTS)))
                problems += 1
        if p.unset_vars:
            warn(tr("{name}: variables without a value: {vars}", name=p.name, vars=", ".join(p.unset_vars)))
            problems += 1
        for env, example in missing_env(p):
            warn(tr("{name}: no {file} (there is {example})", name=p.name, file=env, example=example.name)
                 + (tr(": run Init, its init.sh creates it") if p.init_script.exists() else ""))
            problems += 1
        for warning in p.warnings:
            warn(f"{p.name}: {warning}")
            problems += 1
        for w in p.webhooks:
            if not w.token:
                warn(tr("{name}: bot {service} has an empty {var}", name=p.name, service=w.service, var=w.token_var))
                problems += 1
        if not problems:
            extra = tr(", {n} webhook bot(s)", n=len(p.webhooks)) if p.webhooks else ""
            ok(tr("{name}: {services} services, {links} links", name=p.name,
                  services=len(p.services) + len(p.bot_services), links=len(p.links)) + extra)

    # Ports and compose names across all stacks, the shared infrastructure and stacks missing from the list
    unlisted = unlisted_projects(projects)
    inspect_all(unlisted)
    unlisted = [p for p in unlisted if not p.error]
    for p in unlisted:
        label = tr("{name} (not in the list)", name=p.name)
        if p.compose_name in names:
            fail(tr("{name}: compose name {compose} is also used by {other}", name=label,
                    compose=p.compose_name, other=names[p.compose_name]))
        names.setdefault(p.compose_name, label)
    owners = [(p.name, p.ports) for p in projects if not p.error] + \
        [(tr("{name} (not in the list)", name=p.name), p.ports) for p in unlisted] + shared_ports(CFG.shared_compose)
    clashes = port_clashes(owners)
    for port, who in clashes.items():
        warn(tr("Port {port} is published by: {owners}", port=port, owners=", ".join(who)))
    if not clashes:
        ok(tr("Ports: no overlaps between {n} stacks", n=len(owners)))
    console.print(tr("Failures: {n}", n=failed) if failed else "[green]" + tr("All good") + "[/]")
    if fix:
        listed = [p for p in projects if not p.error]
        fix_wizard(listed + unlisted, env_projects=listed)   # .env only for the projects you work with
    return 1 if failed else 0


USAGE = {
    "en": """\
devmenu                 interactive menu
devmenu init            first-time setup (projects folder, shared infra) → ~/.config/devmenu/config.yml
devmenu doctor          check Docker, the config and every project (why isn't my project listed?)
                        (--fix: bring this machine to the shared infrastructure standard, create .env)
devmenu status          overview table
devmenu up <project>    start a stack       (--bots: with bots, --build: rebuild images,
                        --no-tunnel: without the webhook tunnel)
devmenu down <project>  stop a stack
devmenu links <project> print links         (devmenu open <project> opens them all)
devmenu tunnel <project> [stop]  webhook tunnel for a bot behind NAT (label devmenu.webhook)
""",
    "ru": """\
devmenu                 интерактивное меню
devmenu init            первая настройка (папка проектов, общая инфра) → ~/.config/devmenu/config.yml
devmenu doctor          проверить Docker, конфиг и каждый проект (почему проект не виден?)
                        (--fix — привести машину к стандарту общей инфраструктуры, создать .env)
devmenu status          таблица состояний
devmenu up <проект>     поднять стек        (--bots — с ботами, --build — пересобрать образы,
                        --no-tunnel — без webhook-туннеля)
devmenu down <проект>   остановить стек
devmenu links <проект>  вывести ссылки      (devmenu open <проект> — открыть все)
devmenu tunnel <проект> [stop]  webhook-туннель для бота за NAT (label devmenu.webhook)
""",
}


def cli(argv: list[str]) -> int:
    cmd = argv[0]
    usage = USAGE[LANG]
    if cmd in ("-h", "--help", "help"):
        print(usage)
        return 0
    if cmd == "init":
        return init_wizard()
    if cmd == "doctor":
        return doctor(fix="--fix" in argv)
    projects = load_registry()
    if cmd == "status":
        inspect_all(projects)
        print_overview(projects)
        return 0
    if len(argv) < 2:
        print(usage)
        return 2
    by_name = {p.name: p for p in projects}
    p = by_name.get(argv[1])
    if not p:
        console.print("[red]" + tr("No project {name}. Available: {names}", name=argv[1], names=", ".join(by_name)) + "[/]")
        return 2
    inspect(p)
    if p.error:
        console.print(f"[red]{project_error(p)}[/]")
        return 1
    if cmd == "up":
        up(p, bots="--bots" in argv, build="--build" in argv, tunnel="--no-tunnel" not in argv)
    elif cmd == "down":
        down(p)
    elif cmd == "links":
        for link in p.links:
            print(f"{link.title}\t{link.url}")
    elif cmd == "open":
        for link in p.links:
            open_url(link.url)
    elif cmd == "tunnel":
        if not p.webhooks:
            console.print("[red]" + tr("{name} has no label {label}", name=p.name, label=WEBHOOK_LABEL) + "[/]")
            return 1
        (tunnel_stop if "stop" in argv[2:] else tunnel_start)(p)
    else:
        print(usage)
        return 2
    return 0


def main() -> None:
    """Entry point for `uv run --script`, the devmenu symlink and `uv tool install` (pyproject.toml)."""
    try:
        sys.exit(cli(sys.argv[1:]) if len(sys.argv) > 1 else main_menu())
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
