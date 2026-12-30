#!/usr/bin/env bash
# Runs Renovate once against the repositories of the catalog, on Forgejo: the `renovate` service user of the
# dev machine, in its own rootless Docker engine, from the systemd user timer yggdrasil-renovate.timer
# (platform/systemd, installed by `ygg install`, step renovate-timer). Renovate opens pull requests from
# renovate/* branches into develop; branch-policy accepts them there. A repository on main or master
# (no develop) overrides that with baseBranchPatterns in its own renovate.json.
#
#     scripts/renovate.sh run
#
# Run as the user `renovate`. It runs package-manager code (restores, lockfile updates) while holding a token
# that can push, so it never uses the CI engine or Jenkins: only the engine of the user running this.
# Reads <secrets>/renovate.env, secrets being $YGG_SECRETS_DIR (default /etc/yggdrasil-<user>). Template:
# env/renovate.env.example (RENOVATE_TOKEN; RENOVATE_ENDPOINT, else the catalog's Forgejo API;
# RENOVATE_PLATFORM=gitea and RENOVATE_AUTODISCOVER=false, which nothing else is accepted for; and the
# optional RENOVATE_GITHUB_COM_TOKEN, a GitHub token for reading the release notes and changelogs of
# dependencies hosted there, which Renovate would otherwise fetch under GitHub's anonymous rate limit).
#
# What it adds to that file, on every run:
#   RENOVATE_REPOSITORIES   <owner>/<repo> for every repository of the catalog (`catalog.py repository-names`:
#                           the applications' and the `repositories` entries), the owner being FORGE_OWNER,
#                           else the catalog's, as forge.sh reads it. Renovate never autodiscovers: it visits
#                           these and nothing else the token can see.
#   RENOVATE_CONFIG         the global options: branchPrefix renovate/, baseBranchPatterns develop (the default
#                           a repository's baseBranchPatterns overrides), and no
#                           onboarding: a repository without a Renovate config of its own is skipped
#                           (requireConfig: required) instead of getting an onboarding pull request.
#   GITHUB_COM_TOKEN        the value of RENOVATE_GITHUB_COM_TOKEN, under the name Renovate reads, when
#                           there is one (an empty value is no token: the line is left out).
# The container gets all of it through an --env-file, a copy of renovate.env plus those lines, made
# for this run in the user's runtime directory (mode 600) and removed when the run ends: the tokens are never an
# argument of any command (arguments are readable by every user of the machine) or an -e value.
#
# After the run, however it ended, every image of the engine that is not RENOVATE_IMAGE and that no container
# uses is removed: the image of the version before an update (several GB each) would otherwise stay for ever,
# since nothing else prunes this engine. RENOVATE_IMAGE itself stays, unused as it is between two runs, so the
# daily run does not download it again. Nothing is removed when RENOVATE_IMAGE is not there (a pull that
# failed), and a removal that fails is reported without changing the exit status.
#
# Exit 0 when the container ended well, its status when it did not, 1 for a setting that is wrong (explained
# on stderr, the token never in it), 2 for a command that is not `run`.
set -euo pipefail

die() { echo "renovate: $*" >&2; exit 1; }

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# docker_socket, require_rootless and use_rootless_engine, shared with platform.sh and agent.sh.
# shellcheck source=docker-engine.sh
source "$root/scripts/docker-engine.sh"

# The image, an exact version and the digest of its manifest list: what runs against every repository with a
# push token changes with a commit here (reviewed), never because a tag moved. The -full image, which comes with
# the package managers and toolchains Renovate runs to update lockfiles (node and npm, cargo, dotnet, dart and
# flutter, and the rest). The default (slim) image downloads them on demand through containerbase, several of them
# from GitHub releases (node from containerbase/node-prebuild): without RENOVATE_GITHUB_COM_TOKEN those lookups
# meet GitHub's anonymous rate limit, the tool is not found, and the lockfile update fails ("Artifact update
# problem" on the pull request, a manifest-only change). The full image needs no such download; the token is still
# worth setting, for release notes and for dependencies whose versions come from GitHub. It is several GB, against
# the slim image's few hundred MB. Update both parts together: the
# digest of renovate/renovate:<version>-full on Docker Hub
# (`docker buildx imagetools inspect renovate/renovate:<version>-full`), after reading the release notes.
#
# The full image runs its own toolchains (RENOVATE_BINARY_SOURCE=global): it ignores the SDK a repository asks for
# and updates every lockfile with the versions it was built with. A repository that needs a newer one than the image
# has fails the same way, with the reason in Renovate's comment on the pull request (pub: "The current Dart SDK
# version is 3.13.5. Because maestro requires SDK version ^3.14.0, version solving failed."). Move the image up to
# a release whose base image (renovatebot/base-image's Dockerfile, its `install-tool` lines) has the toolchain the
# repositories need: 45.60.0 has Flutter 3.50.4 and Dart 3.14.5, the Flutter the applications are on. Its .NET SDK
# is 11 (Renovate 45's full image moved to it): nothing runs it here, because no repository has a NuGet lock file
# (packages.lock.json), and the preset's rules are what keep the packages on .NET 10. A repository that adds a lock
# file would have it restored by that SDK: read this again then.
RENOVATE_IMAGE=renovate/renovate:45.60.0-full@sha256:0f62033906dde7a634339200c5af3134c2a12f7d8df05313c3d1a3577e672975

# The global options (see the header): the branches Renovate pushes and opens pull requests from, where they
# go, and what it does with a repository that has no config of its own.
RENOVATE_GLOBAL_CONFIG='{"branchPrefix":"renovate/","baseBranchPatterns":["develop"],"onboarding":false,"requireConfig":"required"}'

usage="usage: renovate.sh run"
[[ "${1:-}" == run && $# -eq 1 ]] || { echo "renovate: $usage" >&2; exit 2; }

catalog() { python3 "$root/scripts/catalog.py" "$@"; }

secrets=${YGG_SECRETS_DIR:-/etc/yggdrasil-$(id -un)}
env_file="$secrets/renovate.env"
[[ -f "$env_file" ]] || die "missing $env_file (template: env/renovate.env.example)"

# Docker reads an --env-file line by line, NAME=value, literally (no quotes, no shell). So does this: a line
# that is not a comment, a blank or NAME=value is refused (by its number: it may be the token), and the
# value is never printed.
names=()
declare -A values=()
line_number=0
while IFS= read -r line || [[ -n "$line" ]]; do
  line_number=$((line_number + 1))
  [[ -n "$line" && "$line" != "#"* ]] || continue
  [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] \
    || die "$env_file, line $line_number: not NAME=value (no quotes, no export, no comment after a value; template: env/renovate.env.example)"
  name=${BASH_REMATCH[1]}
  [[ -z "${values[$name]+set}" ]] || die "$env_file: $name is set twice"
  names+=("$name")
  values[$name]=${BASH_REMATCH[2]}
done <"$env_file"

# What this script computes, or fixes: a copy in the file would be stale, or a way to visit more than the
# catalog lists (or, for GITHUB_COM_TOKEN, a second place for the GitHub token to be: it is written from
# RENOVATE_GITHUB_COM_TOKEN below).
for name in RENOVATE_REPOSITORIES RENOVATE_CONFIG GITHUB_COM_TOKEN; do
  [[ -z "${values[$name]+set}" ]] || die "$name in $env_file: renovate.sh computes it on every run; remove the line"
done
[[ "${values[RENOVATE_PLATFORM]:-gitea}" == gitea ]] \
  || die "RENOVATE_PLATFORM in $env_file must be gitea (Forgejo's platform in Renovate)"
[[ "${values[RENOVATE_AUTODISCOVER]:-false}" == false ]] \
  || die "RENOVATE_AUTODISCOVER in $env_file must be false: Renovate visits the catalog's repositories only"

token=${values[RENOVATE_TOKEN]:-}
[[ -n "$token" ]] || die "RENOVATE_TOKEN must be set in $env_file (template: env/renovate.env.example)"
# Docker takes the value literally, so a token with a quote or a space in it would be a different token.
[[ "$token" =~ ^[A-Za-z0-9._~+/=-]+$ ]] || die "RENOVATE_TOKEN in $env_file has characters a token does not have"
# The GitHub token is optional (an empty value is none), and held to the same rule when there is one.
github_token=${values[RENOVATE_GITHUB_COM_TOKEN]:-}
[[ -z "$github_token" || "$github_token" =~ ^[A-Za-z0-9._~+/=-]+$ ]] \
  || die "RENOVATE_GITHUB_COM_TOKEN in $env_file has characters a token does not have"

# Renovate here is Forgejo's: with a catalog without a forge block (GitHub) there is nothing to run against.
forge_type=$(catalog forge type) || die "cannot read the git server from the catalog"
[[ "$forge_type" == forgejo ]] || die "the catalog's git server is $forge_type: Renovate runs against Forgejo (forge.type in catalog.yaml)"
endpoint=${values[RENOVATE_ENDPOINT]:-}
[[ -n "$endpoint" ]] || endpoint=$(catalog forge api) || die "cannot read Forgejo's API from the catalog"

owner=${FORGE_OWNER:-}
[[ -n "$owner" ]] || owner=$(catalog owner) || die "cannot read the owner from the catalog"
repositories=""
while IFS= read -r repository; do
  [[ -z "$repository" ]] || repositories+="${repositories:+,}$owner/$repository"
done < <(catalog repository-names || die "cannot read the repositories from the catalog")
[[ -n "$repositories" ]] || die "the catalog lists no repository: nothing to run Renovate on"

use_rootless_engine

# The run's own env file, in the runtime directory of the user (tmpfs, theirs alone) when there is one, mode
# 600 from the first byte (umask), removed however the run ends.
run_env=$(umask 077 && mktemp "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}/yggdrasil-renovate.XXXXXX") \
  || die "cannot make a file in ${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}"
trap 'rm -f "$run_env"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
{
  for name in "${names[@]}"; do
    # Written once, below, whichever way each was found (the file's own value is the same, or not there);
    # the GitHub token under the name Renovate reads, and only when there is one.
    case "$name" in
      RENOVATE_ENDPOINT | RENOVATE_PLATFORM | RENOVATE_AUTODISCOVER | RENOVATE_GITHUB_COM_TOKEN) ;;
      *) printf '%s=%s\n' "$name" "${values[$name]}" ;;
    esac
  done
  printf '%s=%s\n' RENOVATE_ENDPOINT "$endpoint" RENOVATE_PLATFORM gitea RENOVATE_AUTODISCOVER false \
    RENOVATE_REPOSITORIES "$repositories" RENOVATE_CONFIG "$RENOVATE_GLOBAL_CONFIG"
  [[ -z "$github_token" ]] || printf '%s=%s\n' GITHUB_COM_TOKEN "$github_token"
} >"$run_env"

status=0
docker run --rm --name yggdrasil-renovate --env-file "$run_env" "$RENOVATE_IMAGE" || status=$?

# The images this run did not use (see the header). By id, so an image with several names goes at once; one a
# container still uses (any container, running or not) is left alone, as `docker image prune --all` would.
remove_old_images() {
  local keep id
  keep=$(docker image inspect --format '{{.Id}}' "$RENOVATE_IMAGE" 2>/dev/null) && [[ -n "$keep" ]] || return 0
  while read -r id; do
    [[ -n "$id" && "$id" != "$keep" ]] || continue
    [[ -z "$(docker ps --all --quiet --filter "ancestor=$id")" ]] || continue
    if docker image rm --force "$id" >/dev/null; then
      echo "renovate: removed the image $id, which this run did not use"
    else
      echo "renovate: could not remove the image $id" >&2
    fi
  done < <(docker image ls --quiet --no-trunc | sort -u)
}
remove_old_images || echo "renovate: could not list the images to remove" >&2
exit "$status"
