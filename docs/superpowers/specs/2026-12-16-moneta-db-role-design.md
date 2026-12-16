# moneta-api's database role on a new volume — short design

Date: 2026-12-16. Repository: yggdrasil (`stacks/moneta-api.proxy.yml`).

## Intent

A new environment's first moneta-api deploy fails: the stack's PostgreSQL starts with only its superuser, and the API
connects as `moneta` to a database `moneta`, neither of which exists. Today the operator creates them by hand in psql
(the hint in `stacks/moneta-api.vars.yml`), one line at a time. Homologation and production were set up that way on
2026-12-16. The owner wants the stack to do it.

## Goals and non-goals

- A new volume gets the role and the database from the environment's own `MONETA_DATA_CONNECTIONSTRING`, with no
  manual step and no new variable.
- Existing volumes (homologation, production) are untouched: nothing runs on them.
- Not a general mechanism for every application: heimdall-api and fortuna-api create their roles from a restore or
  their repository's SQL, and keep doing so.

## Approaches

- **An init script in the stack — chosen.** The `db` service gets a Compose `configs` entry with inline `content`
  (Compose 2.23.1 or later; yggdrasil requires 2.24.0), mounted into `/docker-entrypoint-initdb.d/`. PostgreSQL's
  image runs it once, when it initialises an empty data directory, as the superuser over the local socket.
- A file in `stacks/` bind-mounted: rejected, a relative path in an overlay resolves against the project directory
  (the application's checkout for moneta-api), not `stacks/`.
- A new `DB_APP_PASSWORD` variable that the connection string is built from: rejected, it changes the variables every
  environment already has.

## Design

- The `db` service receives `MONETA_DATA_CONNECTIONSTRING` (required, as the API's is) and the init script.
- The script reads `Host`, `Database`, `Username` and `Password` from the connection string (keys in any case, entries
  separated by `;`, `key=value`). When `Host` is `db` and the three others are present, it runs, through `psql` with
  `ON_ERROR_STOP` and psql variables so names and the password are quoted by psql:
  `CREATE ROLE "<user>" LOGIN PASSWORD '<password>'` and `CREATE DATABASE "<database>" OWNER "<user>"`.
- Anything else (another host, a missing key, a value it can't read such as a quoted one): it logs one line saying
  what it skipped and why, and exits 0, so the database still starts and the operator can still do it by hand (the
  API's own error then says the role is missing). A failing init script would leave an initialised but half-set-up
  volume that the image never retries.
- The password is never logged.
- `stacks/moneta-api.vars.yml`: the connection string's hint drops the manual psql steps and says the first deploy
  creates the role, except on a volume created before this change.
- Docs: the stack's header comment; `docs/variables.md` or the hosts guide where the first deploy is described; the
  CHANGELOG under `[Unreleased]` (Changed).

## Tests

- A test in `scripts/` (test first) that runs the script's text against a real `postgres` container on the rootless
  engine: a connection string with a password creates a role that can log in to its database; a string for another
  host, or without a password, creates nothing and the container still starts; the password appears in no log line.
  It reads the script from the stack file, so it tests what ships. It runs only with `YGG_DOCKER_TESTS=1` and a
  `docker` command, as `test_dashboards.py`'s container tests do; the plan runs it here and records the result.
- The stack still passes the existing stack and variables tests (`test_ygg_setup`'s shipped-description test, the
  variable list, `docker compose config` where the suite runs it).

## Left to the builder

- The script's exact shell (POSIX `sh`, as the image has), and where the parsing helper sits in the YAML.
