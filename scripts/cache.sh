#!/usr/bin/env bash
# The ci agent's caches, for the owner: `ygg cache` runs this as the ci user (scripts/host.sh cache), the user
# whose agent keeps them.
#
#     scripts/cache.sh ls
#     scripts/cache.sh clear <repository> | --all [--docker]
#     scripts/cache.sh clear --docker
#
# ls lists every repository's package cache (scripts/package_cache.py list: size, age, last use), the Flutter
# SDKs of the toolchain cache, and the engine's disk use (images and build cache). clear empties the package cache
# of one repository, or of every one, so their next check downloads everything again; a check that is running keeps
# the snapshot it started from (package_cache.py clear). --docker also removes the engine's whole build cache, which
# the docker build steps of checks reuse (the daily prune keeps it under 40 GB and a week old by itself).
#
# Reads <secrets>/agent.env, secrets being $YGG_SECRETS_DIR (default /etc/yggdrasil-<user>), for
# YGG_TOOLCHAIN_CACHE: without one the agent keeps no package cache, and only --docker has anything to do.
set -euo pipefail

die() {
  echo "cache.sh: $*" >&2
  exit 1
}

usage() {
  echo "usage: scripts/cache.sh ls | clear <repository> | --all [--docker] | clear --docker" >&2
  exit 2
}

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
secrets=${YGG_SECRETS_DIR:-/etc/yggdrasil-$(id -un)}
env_file="$secrets/agent.env"
[[ -f "$env_file" ]] || die "missing $env_file: run this as the ci user (ygg cache does)"
# shellcheck source=/dev/null
cache=$(unset YGG_TOOLCHAIN_CACHE; set -a; . "$env_file"; echo "${YGG_TOOLCHAIN_CACHE:-}") \
  || die "cannot read $env_file: it must be shell-style NAME=value lines (template: env/agent.env.example)"
cache=${cache%/}
[[ -z "$cache" || "$cache" =~ ^/[A-Za-z0-9._/-]+$ ]] \
  || die "YGG_TOOLCHAIN_CACHE in $env_file must be an absolute path of letters, digits, '.', '_', '-' and '/'"
# The user's own rootless engine, as its prune timer reaches it.
export DOCKER_HOST=${DOCKER_HOST:-unix://${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/docker.sock}
packages=(python3 -I "$root/scripts/package_cache.py")

case "${1:-}" in
  ls)
    (($# == 1)) || usage
    if [[ -z "$cache" || ! -d "$cache" ]]; then
      echo "No toolchain cache (YGG_TOOLCHAIN_CACHE in $env_file): the checks keep no packages."
    else
      echo "Package caches ($cache/packages):"
      lines=$("${packages[@]}" list "$cache")
      if [[ -n "$lines" ]]; then printf '%s\n' "$lines" | sed 's/^/  /'; else echo "  none yet"; fi
      echo
      echo "Flutter SDKs ($cache/flutter):"
      if compgen -G "$cache/flutter/*" >/dev/null; then du -sh "$cache"/flutter/*; else echo "  none"; fi
    fi
    echo
    echo "The engine's disk use (docker system df):"
    docker system df
    ;;
  clear)
    shift
    target="" docker=false
    while (($#)); do
      case "$1" in
        --docker) docker=true ;;
        --all) [[ -z "$target" ]] || usage; target=--all ;;
        -*) usage ;;
        *) [[ -z "$target" ]] || usage; target=$1 ;;
      esac
      shift
    done
    [[ -n "$target" ]] || $docker || usage
    if [[ -n "$target" ]]; then
      [[ "$target" == --all || "$target" =~ ^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$ ]] \
        || die "'$target' is not a repository name"
      if [[ -z "$cache" || ! -d "$cache" ]]; then
        echo "No toolchain cache (YGG_TOOLCHAIN_CACHE in $env_file): no package cache to clear."
      else
        "${packages[@]}" clear "$cache" "$target"
      fi
    fi
    if $docker; then
      docker builder prune --all --force
    fi
    ;;
  *) usage ;;
esac
