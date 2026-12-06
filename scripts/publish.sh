#!/usr/bin/env bash
# Publish the tree of HEAD to a separate public repository as one new commit on top of its history.
#
#   scripts/publish.sh "Commit message"
#
# Why not a plain push or a mirror: the private repository's history mentions private projects,
# and the public one uses SHA-256 objects (the private one SHA-1), so git refuses to push between them.
# Only committed files are published (git archive HEAD), never the working tree.
#
# Settings come from the environment or from ~/.config/devmenu/publish.env:
#   PUBLISH_REMOTE   git@github.com:you/devmenu.git
#   PUBLISH_BRANCH   main (default)
#   PUBLISH_NAME, PUBLISH_EMAIL   author of the public commit (e.g. a GitHub noreply address)
#   PUBLISH_DENYLIST file with one grep pattern per line (default ~/.config/devmenu/publish-denylist):
#                    publishing stops if any text file matches one, case-insensitively
set -euo pipefail

message=${1:?usage: scripts/publish.sh "commit message"}
env_file=${XDG_CONFIG_HOME:-$HOME/.config}/devmenu/publish.env
# shellcheck source=/dev/null
[ -f "$env_file" ] && . "$env_file"
remote=${PUBLISH_REMOTE:?set PUBLISH_REMOTE}
branch=${PUBLISH_BRANCH:-main}
name=${PUBLISH_NAME:?set PUBLISH_NAME}
email=${PUBLISH_EMAIL:?set PUBLISH_EMAIL}
denylist=${PUBLISH_DENYLIST:-${XDG_CONFIG_HOME:-$HOME/.config}/devmenu/publish-denylist}

repo_root=$(git rev-parse --show-toplevel)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

git clone --quiet --branch "$branch" "$remote" "$work/public"
find "$work/public" -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +
git -C "$repo_root" archive HEAD | tar -x -C "$work/public"

if [ -s "$denylist" ]; then
  if grep -rnIi --exclude-dir=.git -f <(grep -v '^\s*\(#\|$\)' "$denylist") "$work/public"; then
    echo "publish: denylisted words found (see above), nothing was published" >&2
    exit 1
  fi
else
  echo "publish: no denylist at $denylist, skipping the private-words check" >&2
fi

cd "$work/public"
git add --all
if git diff --cached --quiet; then
  echo "publish: $remote $branch already matches HEAD"
  exit 0
fi
git diff --cached --stat
git -c user.name="$name" -c user.email="$email" commit --quiet -m "$message"
read -rp "Push to $remote ($branch)? [y/N] " answer
if [ "$answer" = y ]; then
  git push --quiet origin "$branch"
  echo "publish: pushed $(git rev-parse --short HEAD)"
fi
