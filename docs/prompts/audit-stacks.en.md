# Task: audit the local stacks for devmenu

**Mode: analysis only.** Do not create, change or delete anything in any project. Do not run
`docker compose up`, `build`, `down`, `init.sh` or migrations. Allowed: reading files and commands
without side effects: `docker compose -f … config`, `docker ps`, `docker network ls`, `devmenu doctor`,
`devmenu status`, `ss -ltn`, `git ls-files`, `git log`.

Search only `projects_dir`, `~/.config/devmenu` and the files the config points at. Do not walk the whole
disk (`find /`, `grep -r /`): it is slow and finds nothing useful.

## Step 0: Docker

Run `docker info` and `docker compose version`. If they fail, stop and report that first: what exactly
does not work and how to fix it (WSL with Docker Desktop: Settings → Resources → WSL integration →
enable this distribution). Ask whether to continue without Docker. Without it you cannot check that a
compose file parses, which ports it publishes after variable substitution or which networks exist; in
such a report mark every conclusion about ports and networks as unverified.

## Context

devmenu is a menu for local docker-compose stacks. All it knows about a project is
`<project>/deploy/local/docker-compose.yml`. Read the sources of the rules first:

- the devmenu README: https://raw.githubusercontent.com/kevinblo/devmenu/main/README.md (fetch it with `curl -fsSL`; there may be no local copy, `uv tool install`
  installs only the script), sections "Adding a project" and
  "Telegram webhook tunnel": compose format, labels, rules;
- `~/.config/devmenu/config.yml`: `projects_dir`, the `projects:` list (if any), the shared
  infrastructure under `shared:`, and in the comments the per-project port ranges and the next free range;
- the shared infrastructure compose file from `shared.compose`: its services, ports and network. Under
  WSL it may live on the Windows drive (`/mnt/c/…`): with Docker Desktop that is fine.

## What to check

Check every folder in `projects_dir` (and one level deeper, for monorepos like `app/app-backend`).
This includes projects without `deploy/local` and projects missing from the `projects:` list. A symlink
to a folder you already checked is the same project: note it and skip it.

1. **Does the project need a local stack?** Decide from the Dockerfile, compose files in the root,
   manifests (`pyproject.toml`, `package.json`, `go.mod`, `composer.json`) and the README. Mark libraries,
   dotfiles, scripts and archives as "not needed", with one sentence why.
2. **If `deploy/local` exists**, check it against the rules:
   - `name:` is set, unique across all stacks and does not clash with test or production stacks
     (suffix `-local`);
   - `docker compose config` passes; if not, quote the last line of the error;
   - ports are published through a variable with a default from the project's range and do not overlap
     with other stacks or the shared infrastructure (`127.0.0.1:8000` and `0.0.0.0:8000` overlap too);
   - databases, Redis, brokers and S3 come from the shared infrastructure instead of being started
     again inside the stack, unless there is a reason (write the reason down), and follow the standard
     (README, "Shared infrastructure standard"): the external network `devmenu-shared`, the hosts
     `postgres`, `mysql`, `redis`, `rabbitmq`, `minio`. Other names (`infra_shared`, `DB_HOST: mariadb`)
     are deviations: propose the replacement; leave what is a machine matter, not a project matter, to
     `devmenu doctor --fix`;
   - external networks exist (`docker network ls`);
   - services opened in a browser have `devmenu.link.NN: "Short|URL"`, and the port in the URL is the
     one in `ports:`;
   - bots are in `profiles: [bot]`; webhook bots (not polling) publish a port and have
     `devmenu.webhook…`, with a different path for each bot;
   - the code is mounted as a volume, and `build:` points at the right context;
   - `env_file`: the files exist, each has a `*.example` next to it, and no secrets are hard-coded in
     the compose file;
   - secrets (passwords, tokens, keys) in **all** compose and env files of the project, not only in
     `deploy/local`: if the file is in git (`git ls-files`, `git log -- <file>`), it is a top-priority
     problem — the secret must be rotated, deleting it from the file does not remove it from history;
   - `init.sh`, if present: executable and idempotent (running it twice breaks nothing); if absent,
     whether one is needed (creating databases, buckets, seed data, generating `.env`);
   - what `devmenu doctor` says about the project.
3. **If there is no `deploy/local` but a stack is needed**, describe what it should be: services, `build`
   context, the dev server command, the port inside the container, proposed host ports from the next free
   range, the shared services it needs (database name, Redis DB number, bucket), env files, links, bots,
   and whether it needs an `init.sh`.
4. **Cross-checks:** overlapping ports and `name:` values across all stacks, including the shared
   infrastructure, test compose files in project roots and containers already running. Projects that are
   in `projects_dir` but not in `projects:`.

## Report format

1. Summary table: project | status (`ok` / `needs changes` / `no stack, needed` / `not needed` /
   `symlink`) | compose name | port range | main problem.
2. For each project with problems: the problems with `file:line`, and for each one what to change and
   why. Describe the changes in words, without ready-made files.
3. Port map: every published port of every stack and of the shared infrastructure, conflicts marked.
4. Proposed port ranges for new or conflicting stacks. Respect the constraints written in the config
   comments (for example, ports bound to an OAuth redirect URI must not change).
5. Order of work: what to fix first because the rest depends on it (shared network, shared
   infrastructure services, unique names).
6. Questions for me: everything that cannot be determined from the code.

Do not copy personal data from configs and `.env` files (tokens, passwords, emails) into the report:
give the variable name, not its value.
