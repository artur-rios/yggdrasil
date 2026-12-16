# moneta-api Database Role Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A new moneta-api database volume gets its `moneta` role and database from `MONETA_DATA_CONNECTIONSTRING` at its first start.

**Architecture:** A Compose `configs` entry with inline `content` in `stacks/moneta-api.proxy.yml`, mounted into the `db` service's `/docker-entrypoint-initdb.d/`, which PostgreSQL's image runs once on an empty data directory.

**Tech Stack:** Docker Compose ≥ 2.24.0, postgres:19.0 image, POSIX sh, Python unittest.

**Spec:** `docs/superpowers/specs/2026-12-16-moneta-db-role-design.md`.

## Global Constraints

- yggdrasil's tests from `scripts/`: `PATH=~/.venvs/yggdrasil/bin:$PATH python3 -m unittest …`, named `test_given_…_when_…_then_…`; `shellcheck *.sh` clean.
- The init script never exits non-zero and never prints the password.
- Escape every `$` in the YAML as `$$` (Compose interpolation); the test reads the shipped text and unescapes it.
- No new variable; `MONETA_DATA_CONNECTIONSTRING` reaches the `db` service as `${MONETA_DATA_CONNECTIONSTRING:?…}`.
- Commits lowercase Conventional Commits, owner-authored through the environment variables, no trailers; `feature/moneta-db-role` from `develop`; CHANGELOG under `[Unreleased]`.

## Review Focus

1. A connection string with keys in another case or order (`password=…;host=db;…`), or with spaces around `=`.
2. A password containing `'`, `"` or `\` (psql variables must quote it; `vars.py` already refuses `'`).
3. A connection string for another host, or missing `Password`: the database still starts with nothing created.
4. The script on an existing volume: never runs (initdb.d only on an empty data directory).
5. The password in `docker logs` of the `db` container: never.

---

### Task 1: The init script, tested against a real PostgreSQL

**Files:**
- Modify: `stacks/moneta-api.proxy.yml` (`db` service: `environment`, `configs`; top-level `configs: moneta-db-init: content: |`)
- Test: `scripts/test_moneta_db_role.py` (new)

**Interfaces:**
- Produces the top-level config `moneta-db-init`, mounted at `/docker-entrypoint-initdb.d/10-moneta-role.sh`.
- The test helper `shipped_script() -> str`: `yaml.safe_load` of the stack file can't read `!reset`, so read it with a loader that keeps unknown tags (or `yaml.compose` and walk to `configs → moneta-db-init → content`), then replace `$$` with `$`.

- [ ] **Step 1: Failing tests** (class skipped unless `YGG_DOCKER_TESTS == "1"` and `shutil.which("docker")`, as `test_dashboards.py`): start `postgres:19.0@<the stack's digest>` with `POSTGRES_PASSWORD`, the env var and the script mounted (read-only bind of a temp file), wait for `pg_isready`, then:
  - `test_given_a_db_connection_string_when_initialised_then_the_role_logs_in_to_its_database` (`psql "host=127.0.0.1 user=moneta dbname=moneta password=…"` inside the container returns `select current_user, current_database()` = `moneta|moneta`, and the database's owner is `moneta`);
  - `test_given_keys_in_another_case_and_order_when_initialised_then_the_role_is_created`;
  - `test_given_another_host_when_initialised_then_nothing_is_created_and_postgres_starts`;
  - `test_given_no_password_when_initialised_then_nothing_is_created_and_the_log_says_why`;
  - `test_given_any_connection_string_when_initialised_then_the_password_is_in_no_log_line`;
  - a non-Docker test, always run: `test_given_the_stack_when_read_then_the_db_service_mounts_the_init_script_and_gets_the_connection_string`.
  Each container removed in `tearDown`/`addCleanup`, by its own id.
- [ ] **Step 2:** `YGG_DOCKER_TESTS=1 python3 -m unittest test_moneta_db_role` → FAIL (no config in the stack).
- [ ] **Step 3:** Write the config's script: parse with `IFS=';'` over the string, lower-case each key, trim spaces; require `host` = `db` and non-empty `database`, `username`, `password`; else `echo "moneta-db-init: skipped: <reason>"` and `exit 0` (sourced scripts: use `return 0` guarded, since the image sources a non-executable `.sh`: mount with `mode: 0555` so it is executed, not sourced). Run `psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres -v u="$user" -v p="$password" -v d="$database"` with `CREATE ROLE :"u" LOGIN PASSWORD :'p';` and `CREATE DATABASE :"d" OWNER :"u";` on stdin; on a psql failure, log `moneta-db-init: could not create …` and exit 0.
- [ ] **Step 4:** Same command → PASS; then `python3 -m unittest test_ygg_setup test_ygg test_catalog test_deploy` → PASS; `docker compose -f stacks/moneta-api.yml -f stacks/moneta-api.proxy.yml config` with dummy values renders the config (run with the variables exported in a subshell).
- [ ] **Step 5:** Commit `feat(stacks): create moneta-api's role on a new db`.

### Task 2: Hint, docs, changelog, pull request

**Files:**
- Modify: `stacks/moneta-api.vars.yml` (the connection string's hint), the header comment of `stacks/moneta-api.proxy.yml`, `CHANGELOG.md` (`[Unreleased]` → Changed), `docs/variables.md` if it describes the first deploy.

- [ ] **Step 1:** The hint says the first deploy on a new volume creates the role and the database from this string; a volume made before this release needs them by hand (the old steps, kept one line). `test_ygg_setup.ShippedDescriptionTests` → PASS.
- [ ] **Step 2:** CHANGELOG entry with **Upgrading:** nothing for existing environments.
- [ ] **Step 3:** `shellcheck *.sh`; the modules above → PASS. Commit `docs: say moneta-api's first deploy makes its role`; push; open the pull request into `develop`.
- [ ] **Step 4:** Once green and the owner approved merging: merge; release yggdrasil (patch) as CONTRIBUTING.md says, as for 0.21.5.
