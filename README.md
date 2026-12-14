# devmenu

**English** · [Русский](README.ru.md)

A terminal menu for the local Docker Compose stacks of all your projects: see what is running,
start and stop stacks, open their URLs, tail logs, get a shell, and expose a Telegram bot webhook
from behind NAT. One Python file; all you need is [`uv`](https://docs.astral.sh/uv/).

![Overview table](docs/overview.svg)

## Why

When you work on a dozen projects, each with its own `docker-compose.yml`, the same chores come
back every day:

- *Which stacks are running, and on which ports?* You end up keeping a list of ports and URLs in
  your head or in a note that is always out of date.
- *`git pull` brought a new dependency, and the container crashes on import.* You have to
  remember which image to rebuild. Rebuilding everything blindly can take half an hour.
- *Every project needs Postgres or Redis.* Running a separate database per stack eats memory, so you
  share one, and then you have to check that it is up before starting a stack.
- *A Telegram bot that uses webhooks cannot be tested locally* because Telegram cannot reach
  `localhost` behind NAT.

devmenu takes care of these chores without a central registry to maintain. **Each project's own
compose file is the source of truth.** Ports, links and bot settings live there as labels, so the
menu and the project never disagree.

## Features

- **Overview table**: the state of every stack (up / partial / stopped), its services, uptime,
  failing healthchecks and its links. Links are clickable in the terminal (Ctrl+click in Windows
  Terminal, iTerm2, GNOME Terminal and others), so you can open them without entering the project.
- **Per-project menu**: up, up with bots, rebuild, stop, restart a service, logs, shell, run
  the project's `init.sh`, open links.
- **Smart rebuild**: on `up`, devmenu rebuilds only the images whose Dockerfile or dependency
  files (`requirements*.txt`, `package*.json`, `*.lock`, `composer.*`, `go.*` …) changed. Code
  is expected to be mounted as a volume, so code changes never trigger a rebuild.
- **Checks before `up`**: is the shared infrastructure running (offers to start it), and are the
  stack's ports free (says which container or process holds them)?
- **Bots on demand**: services with `profiles: [bot]` don't start by default. Start them with
  "Up with bots" or `--bots`.
- **Webhook tunnel for Telegram bots**: a public HTTPS URL through a Cloudflare quick tunnel
  (no account needed), a filtering gateway, and an automatic `setWebhook`.
- **Auto-discovery**: drop a project with `deploy/local/docker-compose.yml` into your projects
  folder and it appears in the menu.

The project menu (here, a stack with a webhook bot):

![Project menu](docs/project-menu.svg)

## Requirements

- Linux, WSL2 or macOS. It is developed and used daily on WSL2. Plain Linux should work, and
  macOS is untested.
- Docker with the Compose v2 plugin (`docker compose`).
- [`uv`](https://docs.astral.sh/uv/). It downloads Python 3.12+ and the three dependencies
  (questionary, rich, pyyaml) on its own. You don't install anything globally.

## Installation

```bash
# 1. uv (skip if you already have it)
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. devmenu as a uv tool: puts `devmenu` into ~/.local/bin
#    (an archive, not git+https: the repo uses SHA-256 objects, which uv's git cannot fetch)
uv tool install https://github.com/kevinblo/devmenu/archive/refs/heads/main.tar.gz

# 3. First-time setup: projects folder, shared infrastructure
devmenu init
```

`devmenu init` asks for:

1. your **projects folder**, and shows the projects it finds there;
2. whether to **auto-discover** projects on every run or keep a fixed list;
3. the compose file of your **shared infrastructure** (Postgres, Redis …), if you have one, and which
   of its services must be up before a stack starts.

It writes `~/.config/devmenu/config.yml`. Running `devmenu` without a config offers the same setup.

Your projects have no `deploy/local` yet? Let an AI agent survey them first: see
[The easy way: set up all projects with an AI agent](#the-easy-way-set-up-all-projects-with-an-ai-agent).

To update: `uv tool install --reinstall https://github.com/kevinblo/devmenu/archive/refs/heads/main.tar.gz`
(`uv tool upgrade` keeps the cached archive). To uninstall: `uv tool uninstall devmenu`, then delete
`~/.config/devmenu` and `~/.local/state/devmenu`.

**From a git checkout** (to hack on it): `git clone https://github.com/kevinblo/devmenu.git ~/devmenu`,
then `~/devmenu/devmenu init`. `devmenu.py` is a [PEP 723](https://peps.python.org/pep-0723/) script,
so `uv` fetches Python and the dependencies on the first run; `init` offers to link
`~/.local/bin/devmenu` to it. Update with `git -C ~/devmenu pull`.

## Usage

```
devmenu                         interactive menu
devmenu init                    first-time setup
devmenu doctor                  check Docker, the config and every project
devmenu doctor --fix            bring this machine to the shared infrastructure standard, create .env
devmenu status                  overview table
devmenu up <project>            start a stack (--bots, --build, --no-tunnel)
devmenu down <project>          stop a stack
devmenu links <project>         print links;  devmenu open <project> — open them all
devmenu tunnel <project> [stop] webhook tunnel for a Telegram bot
```

## Configuration

`~/.config/devmenu/config.yml` (or the path in `$DEVMENU_CONFIG`). Every key is optional. See
[`config.example.yml`](config.example.yml):

```yaml
lang: en                                        # en or ru; default: $DEVMENU_LANG, then your locale
projects_dir: ~/projects
compose_path: deploy/local/docker-compose.yml   # where the stack lives inside a project
# projects:                  # omit to auto-discover (<projects_dir>/*/ and one level deeper)
#   - {name: shop, path: shop}
#   - {name: blog, path: blog/blog-backend}
shared:
  compose: ~/docker-compose.yaml
  containers: [postgres, redis]                 # service names in that compose file
  # aliases: {mysql: mariadb}                   # standard host -> your service (doctor --fix writes these)
  # legacy_networks: [infra_shared]             # old network names, until the projects move
```

## Adding a project

Create `deploy/local/docker-compose.yml` in the project. devmenu reads nothing else.

```yaml
name: shop-local                   # required and unique: devmenu finds the stack's containers by it

services:
  backend:
    build: ../..                   # images with build: are rebuilt when dependencies change
    env_file: [backend.env]
    volumes:
      - ../..:/app                 # mount the code: edits need no rebuild
    ports:
      - "${BACKEND_PORT:-10100}:8000"   # a port from the project's own range, overridable in .env
    environment:
      DB_HOST: postgres            # a standard host name, see "Shared infrastructure standard"
    networks: [default, shared]
    labels:
      devmenu.link.01: "Site|http://localhost:${BACKEND_PORT:-10100}/"
      devmenu.link.02: "Admin|http://localhost:${BACKEND_PORT:-10100}/admin/"

  bot:
    profiles: [bot]                # not started by a plain `up`
    build: ../../bot
    env_file: [bot.env]
    # Webhook bot (not polling)? Publish a port and add:
    # ports: ["${BOT_PORT:-10102}:80"]
    # labels:
    #   devmenu.webhook: "/webhook|TELEGRAM_BOT_TOKEN|TELEGRAM_WEBHOOK_SECRET"

networks:
  shared:                          # the standard network of the shared infrastructure
    external: true
    name: devmenu-shared
```

Rules:

- **`name:` is required.** Without it Compose names the project after its folder. That folder is
  `local` for every project, so the stacks would overwrite each other.
- **Links**: `devmenu.link.<NN>: "Title|URL"` on any service, sorted by `NN`. Keep the titles short:
  the table cuts long titles at the first word and drops anything in brackets. `${VAR:-default}` is
  expanded by `docker compose config`, so the link uses the same port as `ports:`.
- **Ports**: give each project its own range (`101xx`, `102xx` …) and publish ports through a variable
  with a default. Port conflicts with running containers are checked before `up`; `devmenu init` and
  `devmenu doctor` list ports that two stacks would both publish (only a report: change them in the
  project's compose or `.env`).
- **Profiles**: any service with `profiles:` counts as a bot and is not started by default.
- **`init.sh`** next to the compose file (executable and idempotent: databases, buckets, seed data,
  `.env` generation) adds an "Init" menu item.
- Check the result with `devmenu doctor`: it reports a broken compose file, a missing `name:`, a
  missing external network, malformed labels, and ports or compose names shared by two stacks. The port
  check also covers the shared infrastructure and, with an explicit `projects:` list, the stacks in
  `projects_dir` left out of it: they can still be started by hand. A symlinked folder counts as the
  same project.

### Shared infrastructure standard

Two people run the same project on two machines whose shared infrastructure differs: a network
named `infra_shared` here and `home_shared-net` there, MySQL as `mysql` here and `mariadb` there.
After every `git pull` the stack breaks on one of them. devmenu fixes this with one convention instead
of per-machine edits to the projects:

- **projects** reach shared services over the external network **`devmenu-shared`**, by the standard
  host names **`postgres`, `mysql`, `redis`, `rabbitmq`, `minio`**;
- **devmenu** makes every machine answer to those names: it creates the network, attaches the running
  shared services to it and gives each the standard name as a network alias (`mariadb` also answers
  as `mysql`).

Where it lives: the standard itself is fixed in devmenu. How a machine meets it is in that machine's
`config.yml`, under `shared:` (`aliases`, `legacy_networks`), never in a project. What a project needs
is in its compose file.

`devmenu doctor` reports both sides: shared services that are not on the network under their names,
and projects that use another network or a non-standard host (`DB_HOST: mariadb`), or lack a `.env`
next to a `.env.example` in their root. `devmenu doctor --fix` asks what it cannot guess ("shop
needs the host mysql: which shared service is it?") and writes the answers to `config.yml`, keeping
its comments; the old file goes to `config.yml.bak`. It also offers to attach the shared
infrastructure to an old network a project still uses (`legacy_networks`), so the project runs
before it is migrated, and to create a missing `.env` from its example, asking for the empty values (not for a project with an
`init.sh`: that script writes its `.env` itself, with generated passwords, so `doctor` points to Init
instead; and only for projects in your list).
Project files other than `.env` are never changed.

In the shared infrastructure's own compose file, declare the network as external and give the
containers that are not named after a standard host a permanent alias:

```yaml
services:
  mariadb:
    networks:
      shared:
        aliases: [mysql]
networks:
  shared:
    external: true
    name: devmenu-shared   # devmenu creates it before starting the shared services
```

Gotchas:

- **The network must be external.** If the shared compose owns `devmenu-shared` (no `external: true`)
  and devmenu created it first (any `up` does), compose refuses the network it did not create, and the
  other way round. With `external: true` the order does not matter. Without devmenu, create it once:
  `docker network create devmenu-shared`. `doctor` warns about a shared compose that owns it.
- **No IP addresses in projects.** `DB_HOST=192.168.1.44` works on one machine only; `doctor` flags it.
- Network aliases live in the container, not in the image or the compose file: recreating a shared
  container loses them. devmenu reapplies the standard before every `up`, so this heals itself.
- Docker cannot add an alias to a network a container is already on: devmenu reconnects it and keeps
  its old aliases. That drops the service's open connections for a moment, so `doctor --fix` asks
  first.
- `legacy_networks` is a bridge, not a destination: `doctor` keeps warning about such projects until
  their compose uses `devmenu-shared`.

### The easy way: set up all projects with an AI agent

[docs/prompts/audit-stacks.en.md](docs/prompts/audit-stacks.en.md) ([Russian](docs/prompts/audit-stacks.ru.md))
is a prompt for a coding agent (Claude Code or similar). The agent goes through every folder in
`projects_dir`. It checks each `deploy/local` against the rules above, describes the stack for projects
that have none, and draws a port map with a proposed range for each stack. The mode is analysis only:
the agent changes no files, and you make the changes after reading its report.

When to run it:

1. **after `devmenu init`**: the prompt reads `config.yml` (projects folder, shared infrastructure,
   the port ranges in its comments), so it has nothing to go on before `init`;
2. **before the first `up`**, so overlapping ports and `name:` values are found before the stacks
   break each other;
3. later, when a new project appears, when stacks move to the shared infrastructure, or when
   `devmenu doctor` shows many warnings.

Order on a new machine: `devmenu init` → `devmenu doctor` → the agent → the changes from its report →
`devmenu init` again if you keep a fixed project list → `devmenu doctor`.

Run the agent from `projects_dir`. The prompt is fetched from GitHub, because `uv tool install` installs
only the script. From a git checkout you can use `"$(cat docs/prompts/audit-stacks.en.md)"` instead.

```bash
cd ~/projects
PROMPT="$(curl -fsSL https://raw.githubusercontent.com/kevinblo/devmenu/main/docs/prompts/audit-stacks.en.md)"

# Claude Code: interactive, you can ask follow-up questions after the report
claude "$PROMPT"
# Claude Code: prints the report and exits
claude -p "$PROMPT" > audit.md

# ChatGPT: through the Codex CLI (the ChatGPT website cannot see your files)
codex "$PROMPT"
codex exec "$PROMPT" > audit.md
```

The prompt already forbids changes. For a hard guarantee add `--permission-mode plan` (Claude Code) or
`--sandbox read-only` (Codex). Without a prompt for permission, the non-interactive runs may then skip
checks such as `docker compose config`, so start with the interactive run.

## Telegram webhook tunnel

A polling bot (for example aiogram's `start_polling`) works behind NAT without any help. A
webhook bot needs a public HTTPS URL. Mark its service with:

```yaml
labels:
  devmenu.webhook: "/path/to/webhook|TOKEN_VARIABLE[|SECRET_VARIABLE]"
```

and the service must publish a port. A stack with several webhook bots gives each one its own label:
`devmenu.webhook.support`, `devmenu.webhook.admin` … (any suffix; the paths must differ). On `up` (or from the menu, or with `devmenu tunnel <project>`)
devmenu then:

1. reads each bot's token from its service's environment and shows the bot's username and its
   current webhook;
2. starts a separate compose project, `devmenu-tunnel-<stack>`, generated in
   `~/.local/state/devmenu/tunnel/<stack>/` (the nginx config there holds the secret and is `0600`):
   **cloudflared** (quick tunnel, `*.trycloudflare.com`) → **nginx gateway** → the published port;
3. waits until the gateway answers through the tunnel, then calls `setWebhook` with a
   `secret_token` for every bot.

The gateway lets through **only** `POST` requests to the webhook path that carry the right
`X-Telegram-Bot-Api-Secret-Token`. Everything else gets 403 or 404, so your local admin panel is
not exposed to the internet. The secret is random unless the third label field names a variable:
use that if your app checks the secret itself.

Safety: a bot has exactly one webhook, so pointing a production bot at your laptop would take
production down. If the current webhook is not a devmenu tunnel, devmenu warns in red and
defaults to "no", even without a terminal. Use a separate test bot locally.

Notes: a quick tunnel's URL changes every time it starts, and devmenu re-registers the webhook.
`down` stops the tunnel but keeps the webhook, so Telegram queues updates until the next `up`. After
a Docker restart, start the tunnel again: it uses `restart: "no"` on purpose, because a silently
restarted tunnel would get a new URL that Telegram doesn't know.

### Fixed address: a named tunnel

If you have a domain on Cloudflare, a named tunnel gives a stable hostname:

1. Cloudflare dashboard → Zero Trust → Networks → Tunnels → *Create a tunnel* (cloudflared).
2. Add a *public hostname*, e.g. `bots.example.com`, with the service `http://gate:80`
   (`gate` is the gateway container next to cloudflared).
3. Save the tunnel token to a file readable only by you and add to the config:

   ```yaml
   tunnel:
     hostname: bots.example.com
     token_file: ~/.config/devmenu/tunnel-token   # or export DEVMENU_TUNNEL_TOKEN
   ```

The token reaches cloudflared as the `TUNNEL_TOKEN` environment variable, so `docker inspect` on that
container shows it. One hostname serves one stack at a time: devmenu refuses to start a second one
until you stop the first.

## Design notes

- **`up` always starts the whole stack**, not a list of services. Compose then also recreates
  services that use `network_mode: service:X` when X is recreated. Otherwise they stay attached
  to the deleted container's network and their port silently stops answering.
- **The rebuild fingerprint** covers the `build:` section (including `dockerfile_inline`), the
  Dockerfile, and the dependency files that git tracks in the build context. It is stored in
  `~/.local/state/devmenu/builds.json`. On the first run, when there is no record yet, devmenu
  compares the inputs' modification times with the existing image's creation date instead of
  rebuilding everything: some images download large artifacts from slow servers. If a build fails,
  the stack starts on the previous image and the build is retried on the next `up`. Ctrl+C
  interrupts a long build the same way.
- **No unconditional `--build`**: it fails when an external artifact downloaded during the build
  has changed.
- **Workers are not restarted automatically** after code changes. Use "Restart service".
- **Without a terminal** (cron, pipes, `! devmenu …` inside an AI coding assistant) yes/no
  questions take their default answer and print it. Dangerous questions default to "no".

## Development

```bash
uv run --group dev pytest        # unit tests; tests/test_compose.py also needs docker compose
uv run --group dev ruff check .
```

User-facing messages are written in English inside `tr("…")`, and the `RU` dictionary in `devmenu.py`
holds their Russian translations. `tests/test_i18n.py` fails when a message has no translation
or the `{placeholders}` differ, so keep each `tr()` argument a single string literal.
The screenshots in `docs/` are generated from the real drawing code and made-up projects:
run `scripts/screenshots.py` after changing the table or the menu.
The dependencies are listed twice, in the PEP 723 header of `devmenu.py` and in `pyproject.toml`:
change both.

Maintainers publish to GitHub with `scripts/publish.sh "message"`: see the comment at its top for why
it is a snapshot and not a push.

## License

[Apache-2.0](LICENSE)
