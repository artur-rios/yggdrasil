#!/usr/bin/env bash
# Moves one environment's database to a new PostgreSQL major version, inside the volume its stack's `db` service
# mounts (`<application>-<environment>_db`, stacks/heimdall-api.proxy.yml and stacks/fortuna-api.proxy.yml).
#
#     scripts/postgres-upgrade.sh upgrade [--retry] <application> <environment>
#     scripts/postgres-upgrade.sh remove-old <application> <environment>
#
# Run as ygg on the Application Server, on its rootless engine, after `git pull` brought the stacks that run
# TO_IMAGE (docs/hosts.md, "Upgrading PostgreSQL"). A new major version cannot start on the old one's data, and
# each image keeps its data in /var/lib/postgresql/<major>/docker: the new version's directory sits next to the
# old one in the same volume, which is left as it is until remove-old.
#
# upgrade stops the environment's running containers, starts FROM_IMAGE on the old data in a temporary container,
# dumps its roles and each database with TO_IMAGE's client, initialises TO_IMAGE's directory with the superuser
# password from the variables store (DB_SUPERUSER_PASSWORD), restores them there and compares every database and
# the roles with what was dumped. Only then does it mark the new directory as upgraded, which the stacks' guard
# requires before it starts the new version next to the old data. The environment stays stopped: `ygg deploy`
# starts it on the new version, and the closing message names the version the environment ran and the commit to
# check out first, since `ygg deploy` builds whatever its checkout holds. When anything fails the temporary containers go, the containers it stopped start
# again on the old version, and the new directory is left for a look: `upgrade --retry` removes it and starts
# over. An environment already upgraded is left alone.
#
# remove-old deletes the old version's directory of an upgraded environment, once it runs well on the new one:
# until then, going back is a revert of the stacks' image and a deploy (losing what was written since).
set -euo pipefail
# The dumps hold the databases: the directories and files are the user's alone.
umask 077
die() { echo "postgres-upgrade: $*" >&2; exit 1; }
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# use_rootless_engine, shared with backup.sh and platform.sh.
# shellcheck source=docker-engine.sh
source "$root/scripts/docker-engine.sh"

# The version the stacks ran, pinned as they pinned it, and the one they run now (test_postgres_upgrade.py checks
# that the stacks name TO_IMAGE).
FROM_MAJOR=18
FROM_IMAGE=postgres:18.6@sha256:edb0c08dc33befd0262ab3b5cf1c4f3f8cfd8b09e88c05b45adee29d6761ddb6
TO_MAJOR=19
TO_IMAGE=postgres:19.0@sha256:4ea94de574c17f0372722806c949757050fbb1cd7648410fe45d6bba275cc00e
DATA=/var/lib/postgresql
# Where the temporary new-version server mounts the volume. Not DATA: on its default PGDATA, the image refuses to
# initialise next to another version's data (as the stacks' db service must); the directory is the same.
UPGRADE_DATA=/upgrade
# The file in the new version's directory that says the upgrade finished; the stacks' guard looks for it.
MARKER=$UPGRADE_DATA/$TO_MAJOR/upgraded-from-$FROM_MAJOR
START_WAIT=${POSTGRES_START_WAIT:-120}
WORK=${POSTGRES_UPGRADE_DIR:-$HOME/postgres-upgrade}

usage="usage: postgres-upgrade.sh upgrade [--retry] <application> <environment> | remove-old <application> <environment>"
command=${1:-}
retry=""
if [[ "$command" == upgrade && "${2:-}" == --retry ]]; then
  retry=1
  set -- "$1" "${@:3}"
fi
[[ "$command" =~ ^(upgrade|remove-old)$ && $# -eq 3 ]] || die "$usage"
app=$2 environment=$3
for name in "$app" "$environment"; do
  [[ "$name" =~ ^[a-z0-9][a-z0-9-]*$ ]] || die "not an application or environment name: '$name'; $usage"
done
project=$app-$environment
volume=${project}_db
old=ygg-postgres-upgrade-$project-$FROM_MAJOR
new=ygg-postgres-upgrade-$project-$TO_MAJOR

vars() {
  if [[ -n "${YGG_VARS_PY:-}" ]]; then "$YGG_VARS_PY" "$@"; else python3 "$root/scripts/vars.py" "$@"; fi
}

# volume_state: upgraded (the new version's directory carries the marker), none (no old data to move), partial (a
# new version's directory without the marker: an upgrade that did not finish) or ready.
volume_state() {
  # shellcheck disable=SC2016 # expanded by the container's shell
  docker run --rm --volume "$volume:$DATA" "$TO_IMAGE" sh -c '
    if [ -f "$1/$3/upgraded-from-$2" ]; then echo upgraded
    elif [ ! -f "$1/$2/docker/PG_VERSION" ]; then echo none
    elif [ -e "$1/$3" ]; then echo partial
    else echo ready; fi' sh "$DATA" "$FROM_MAJOR" "$TO_MAJOR"
}

# wait_ready <container>: over TCP, as the stacks' health check: while a new directory is initialised the image runs
# a server on the socket only. A container that stopped is not waited for: its log says why.
wait_ready() {
  local i
  for ((i = 0; i < START_WAIT; i++)); do
    docker exec "$1" pg_isready --quiet --username postgres --host 127.0.0.1 2>/dev/null && return 0
    if [[ "$(docker inspect --format '{{.State.Running}}' "$1" 2>/dev/null)" != true ]]; then
      echo "postgres-upgrade: $1 stopped; the end of its log:" >&2
      docker logs --tail 30 "$1" >&2 2>&1 || true
      return 1
    fi
    sleep 1
  done
  echo "postgres-upgrade: $1 did not accept connections within ${START_WAIT}s" >&2
  return 1
}

# dump_lines: a dump without its comments and the \restrict lines, whose key is new on every run.
dump_lines() { grep -vE '^(--|\\(un)?restrict )' || true; }
# role_lines: the same, without the superuser, whom each version's image makes with its own password hash.
role_lines() { dump_lines | grep -vE '^(CREATE|ALTER) ROLE postgres[ ;]' || true; }

# The temporary containers, removed on the way out, and the stack's containers this run stopped, started again on
# the way out unless the upgrade finished.
temporary=() stopped=() finished=""
remove_container() {
  docker stop --timeout 60 "$1" >/dev/null 2>&1 || true
  # --volumes: the anonymous volume the image declares, which the new-version server leaves unused.
  docker rm --force --volumes "$1" >/dev/null 2>&1 || true
}
cleanup() {
  local status=$? container
  for container in ${temporary[@]+"${temporary[@]}"}; do remove_container "$container"; done
  temporary=()
  if [[ -z "$finished" ]] && ((${#stopped[@]})); then
    docker start "${stopped[@]}" >/dev/null || echo "postgres-upgrade: could not start ${stopped[*]} again" >&2
    echo "postgres-upgrade: $project runs on PostgreSQL $FROM_MAJOR again, as before" >&2
  fi
  exit "$status"
}

# The version deployed in the environment, running or stopped: its application image's tag without the
# `<environment>-` prefix (as scripts/host.sh's running_version reads it), or nothing. deployed_version
deployed_version() {
  local listed image
  # Captured first, so that a failing docker stops the run under set -e.
  listed=$(docker ps --all --filter "label=com.docker.compose.project=$project" --format '{{.Image}}')
  while IFS= read -r image; do
    [[ "$image" == *:* && "$image" != postgres:* ]] || continue
    image=${image##*:}
    echo "${image#"$environment"-}"
    return 0
  done <<<"$listed"
}

case $command in
  upgrade)
    use_rootless_engine
    docker volume inspect "$volume" >/dev/null 2>&1 || die "no volume $volume on this engine"
    state=$(volume_state) || die "could not read $volume"
    case $state in
      upgraded)
        echo "postgres-upgrade: $project is already on PostgreSQL $TO_MAJOR"
        exit 0
        ;;
      none) die "$volume holds no PostgreSQL $FROM_MAJOR data to move" ;;
      partial)
        [[ -n "$retry" ]] || die "$volume holds PostgreSQL $TO_MAJOR data from an upgrade that did not finish; look at it, then run again with --retry, which removes it first"
        echo "postgres-upgrade: removing the PostgreSQL $TO_MAJOR data of the upgrade that did not finish"
        docker run --rm --volume "$volume:$DATA" "$TO_IMAGE" rm -rf "$DATA/$TO_MAJOR"
        ;;
    esac

    # The superuser's password: the new directory is initialised with it, as the stack's db service would, and the
    # clients use it to reach the old server. Only ever in the environment: `--env NAME` hands it to the container.
    password=$(vars get "$app@$environment" DB_SUPERUSER_PASSWORD --reveal 2>/dev/null) && [[ -n "$password" ]] \
      || die "no DB_SUPERUSER_PASSWORD for $app@$environment in the variables store"
    export PGPASSWORD=$password POSTGRES_PASSWORD=$password
    unset password

    mkdir -p "$WORK"
    dir=$(mktemp -d "$WORK/$project.$(date +%Y%m%d-%H%M%S).XXXX")
    trap cleanup EXIT
    trap 'exit 130' INT TERM

    version=$(deployed_version)
    # Captured first, not read from a process substitution, so that a command that fails stops the run.
    listed=$(docker ps --quiet --filter "label=com.docker.compose.project=$project")
    running=()
    [[ -z "$listed" ]] || mapfile -t running <<<"$listed"
    if ((${#running[@]})); then
      echo "postgres-upgrade: stopping $project"
      docker stop "${running[@]}" >/dev/null
      stopped=("${running[@]}")
    fi

    # The old data, served by the old version, read by the new version's client (the one to dump with).
    echo "postgres-upgrade: dumping $project's PostgreSQL $FROM_MAJOR data into $dir"
    temporary+=("$old")
    docker run --detach --name "$old" --volume "$volume:$DATA" "$FROM_IMAGE" >/dev/null
    wait_ready "$old"
    client=(docker run --rm --network "container:$old" --env PGPASSWORD "$TO_IMAGE")
    "${client[@]}" pg_dumpall --roles-only --host 127.0.0.1 --username postgres >"$dir/roles.sql"
    # Only roles and the databases are moved: the postgres database must hold nothing of its own.
    tables=$("${client[@]}" psql -X -At --host 127.0.0.1 --username postgres --dbname postgres \
      --command "SELECT count(*) FROM pg_stat_user_tables")
    [[ "$tables" == 0 ]] || die "the postgres database of $project has $tables tables of its own, which this script does not move"
    listed=$("${client[@]}" psql -X -At --host 127.0.0.1 --username postgres --dbname postgres \
      --command "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' ORDER BY 1")
    databases=()
    [[ -z "$listed" ]] || mapfile -t databases <<<"$listed"
    for database in ${databases[@]+"${databases[@]}"}; do
      "${client[@]}" pg_dump --host 127.0.0.1 --username postgres --format=custom "$database" >"$dir/$database.dump"
      "${client[@]}" pg_dump --host 127.0.0.1 --username postgres --create "$database" >"$dir/$database.sql"
    done
    remove_container "$old"
    temporary=()

    echo "postgres-upgrade: restoring into PostgreSQL $TO_MAJOR"
    temporary+=("$new")
    docker run --detach --name "$new" --env POSTGRES_PASSWORD --env "PGDATA=$UPGRADE_DATA/$TO_MAJOR/docker" \
      --volume "$volume:$UPGRADE_DATA" "$TO_IMAGE" >/dev/null
    wait_ready "$new"
    role_lines <"$dir/roles.sql" \
      | docker exec --interactive "$new" psql -X -q -v ON_ERROR_STOP=1 --username postgres --dbname postgres
    for database in ${databases[@]+"${databases[@]}"}; do
      docker exec --interactive "$new" pg_restore --username postgres --dbname postgres --create --exit-on-error \
        <"$dir/$database.dump"
    done

    # The same roles and databases, object for object, or the upgrade does not count.
    if ! diff <(role_lines <"$dir/roles.sql") \
      <(docker exec "$new" pg_dumpall --roles-only --username postgres | role_lines) >"$dir/roles.diff"; then
      die "the roles differ after the restore: $dir/roles.diff; run again with --retry once it is understood"
    fi
    for database in ${databases[@]+"${databases[@]}"}; do
      if ! diff <(dump_lines <"$dir/$database.sql") \
        <(docker exec "$new" pg_dump --username postgres --create "$database" | dump_lines) >"$dir/$database.diff"; then
        die "$database differs after the restore: $dir/$database.diff; run again with --retry once it is understood"
      fi
      rm "$dir/$database.diff"
    done
    rm "$dir/roles.diff"
    docker exec "$new" sh -c "touch $MARKER"
    finished=1
    remove_container "$new"
    temporary=()
    echo "postgres-upgrade: $project's ${#databases[@]} database(s) are on PostgreSQL $TO_MAJOR; the PostgreSQL $FROM_MAJOR data stays next to them until remove-old"
    # ygg deploy builds whatever the application's checkout holds, and nothing keeps it at the deployed version:
    # without the checkout first, it would put another version (an old one, say) into the environment.
    checkout=${YGG_APPS_DIR:-$HOME/yggdrasil-apps}/$app
    if [[ "$version" =~ -([0-9a-f]{7,40})$ ]]; then
      echo "postgres-upgrade: $project stays stopped. It ran $version: deploy that version on the new data with"
      echo "  git -C $checkout fetch origin && git -C $checkout checkout ${BASH_REMATCH[1]}"
      echo "  ygg deploy $environment $app $checkout $version"
      echo "postgres-upgrade: ygg deploy builds what the checkout holds, which nothing keeps at the deployed version"
    else
      echo "postgres-upgrade: $project stays stopped: start it on the new version with"
      echo "  ygg deploy $environment $app"
      echo "postgres-upgrade: ygg deploy builds what $checkout holds: check it out at the version to run first"
    fi
    echo "postgres-upgrade: the dumps are in $dir (delete them once you no longer need them)"
    ;;
  remove-old)
    use_rootless_engine
    docker volume inspect "$volume" >/dev/null 2>&1 || die "no volume $volume on this engine"
    state=$(volume_state) || die "could not read $volume"
    [[ "$state" == upgraded ]] || die "$project was not upgraded to PostgreSQL $TO_MAJOR ($state): its PostgreSQL $FROM_MAJOR data stays"
    docker run --rm --volume "$volume:$DATA" "$TO_IMAGE" rm -rf "$DATA/$FROM_MAJOR"
    echo "postgres-upgrade: $project's PostgreSQL $FROM_MAJOR data is removed"
    ;;
esac
