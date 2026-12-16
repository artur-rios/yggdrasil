# The variables store

Each machine can keep its environment variables and secrets in one encrypted database, managed from
the command line, instead of hand-edited env files. A value shared by several applications or
environments is defined once, every change is recorded and can be rolled back, and no value sits in
a file in clear.

It is opt-in: until you run `ygg vars init`, every script reads the env files as before.
Reference for everything below is `scripts/vars.py`, which `ygg vars <command>` runs.

- [What it is](#what-it-is)
- [Scopes and layers](#scopes-and-layers)
- [References](#references)
- [Commands](#commands)
- [Secrets and masking](#secrets-and-masking)
- [Values the store refuses](#values-the-store-refuses)
- [Description files](#description-files)
- [Moving to the store](#moving-to-the-store)
- [Backup and recovery](#backup-and-recovery)
- [How deploys use it](#how-deploys-use-it)

## What it is

One database per machine, nothing shared between machines:

| File | Default location | What |
|---|---|---|
| `vars.db` | `/etc/yggdrasil/vars.db` | SQLite: the variables and their history |
| `vars.key` | `/etc/yggdrasil/vars.key` | The key every value is encrypted with |

Both are owned like the secrets directory (its owner, the operator of [setup.md](setup.md), group
`docker`), mode `0640`: run `vars init` as that owner, without `sudo`. `YGG_SECRETS_DIR` moves them,
as for the env files. It holds:

- the **platform's** settings: `platform.env` and `acme.env`;
- every **application's** variables in every environment of the machine;
- the **history**: who changed what, when, from which value to which.

It needs Python 3.10 or later with PyYAML and the `cryptography` package
(`apt install python3-cryptography` on Ubuntu, `pip install cryptography` on Windows). The Jenkins
agent image installs it.

The database uses SQLite's classic rollback journal, not WAL, so the Jenkins agent can open it from
a read-only mount while you write on the host.

## Scopes and layers

Every variable lives in a **scope**:

| Scope | Applies to |
|---|---|
| `platform` | `platform.env`: the platform stack of this machine |
| `platform:acme` | `acme.env`: the DNS provider's credentials, apart so that only Traefik gets them |
| `@<environment>` | Every application in that environment |
| `<application>` | That application in every environment |
| `<application>@<environment>` | That application in that environment |

Application and environment ids are checked against `catalog.yaml` when you set or import.

An application's variables in an environment are the union of three scopes. For a key in more than
one, the most specific wins:

1. `<application>@<environment>`
2. `<application>`
3. `@<environment>`

The platform scopes never mix into applications.

For example, with these values:

```bash
ygg vars set @development DB_HOST=postgres.example.com
ygg vars set heimdall-api LOCALE=en-US
ygg vars set heimdall-api@development DB_NAME=heimdall_dev DB_PASSWORD=-
```

`--resolved` shows what `heimdall-api` gets in development, and where each value comes from:

```console
$ ygg vars list heimdall-api@development --resolved
DB_HOST=postgres.example.com  (env)
DB_NAME=heimdall_dev  (app@env)
DB_PASSWORD=••••••r2  (app@env)
LOCALE=en-US  (app)
```

`fortuna-api` in development gets `DB_HOST` from the same `@development` value, and sets its own
`DB_NAME`. Change `DB_HOST` once, in `@development`, and both applications follow at their next
deploy. An application can still override it with its own `DB_HOST` in either narrower scope.

## References

A value that is exactly `${ref:<application>:<KEY>}` is replaced by that application's `<KEY>`, as
resolved in the **same environment**. This is how fortuna-api follows heimdall-api's token issuer:

```bash
ygg vars set fortuna-api FORTUNA_AUTH_TOKEN_ISSUER='${ref:heimdall-api:HEIMDALL_AUTH_TOKEN_ISSUER}'
```

```console
$ ygg vars list fortuna-api@development --resolved
FORTUNA_AUTH_TOKEN_ISSUER=heimdall  (ref → heimdall-api:HEIMDALL_AUTH_TOKEN_ISSUER)
```

A reference to a secret is masked like the secret itself.

Rules:

- **One level.** The target is used after its own layers are resolved, but a target that is itself a
  reference is an error (`reference to a reference`). So there are no chains and no loops.
- **Applications only.** In `platform` or `platform:acme` a reference is refused.
- **The whole value.** `prefix-${ref:...}` is a literal string, not a reference.
- **The target must exist** in that environment. If not, `vars check` and the deploy of that
  application fail and name it (an environment this machine does not run is only a warning):

  ```text
  error: fortuna-api@production A -> heimdall-api:NOPE: heimdall-api has no NOPE in production
  ```

## Commands

Run them as `ygg vars <command>` (or `python3 scripts/vars.py <command>`). Every command
that writes records a history entry with the user (`$SUDO_USER`, else `$USER`), the time and the
command.

The CLI explains itself: `ygg vars` (or `vars --help`) prints every command, the scopes,
examples, exit codes and environment variables; `ygg vars <command> --help` explains one
command and each of its options.

| Command | Does |
|---|---|
| `vars init` | Creates `vars.db` and `vars.key` (refuses if either exists). Prints the key once and waits until you type `saved`: store it in a password manager first. Any other answer, end of input, Ctrl-C or a failure removes both files again |
| `vars set <scope> KEY=value [KEY=value ...] [--secret\|--no-secret]` | Creates or updates variables. `KEY=-` asks for the value with echo off, so a secret stays out of your shell history |
| `vars get <scope> KEY [--reveal]` | One stored value of that scope (not resolved). Exit 1 when absent |
| `vars list <scope> [--resolved] [--reveal] [--keys]` | The scope's variables. `--resolved` (for `<application>@<environment>`) shows the effective set and where each value came from. `--keys` prints names only |
| `vars unset <scope> KEY [KEY ...]` | Deletes variables. Exit 1 when one is absent |
| `vars edit <scope> [--reveal]` | Opens the scope as `KEY='value'` lines in `$EDITOR` (default `nano`). Secrets are masked; a masked line left alone keeps its value, a deleted line removes the variable. The whole edit is validated before anything is written; a rejected edit writes nothing and keeps your text in a `0600` file whose path the error names. `ygg config` uses it |
| `vars history [<scope>] [KEY] [--limit N] [--reveal]` | Newest first: id, time, user, command, scope, key, old → new |
| `vars rollback <id> [--force]` | Restores the state before change `<id>` (re-creates, restores or deletes the key), recorded as a new change. Refuses when the key changed again after `<id>`, unless `--force` |
| `vars import <scope> <file> [--replace]` | Reads env-file text into a scope, each value as Compose read it from the file: single-quoted literally, `$$` as `$` when unquoted or double-quoted, where any other `$` (Compose interpolation) is refused naming the line. Without `--replace`, keys already set are left alone and reported |
| `vars import --all [--dir <secrets dir>] [--move-up ask\|yes\|no]` | Imports every env file of the machine: see [Moving to the store](#moving-to-the-store) |
| `vars export <scope> [--resolved]` | Env-file text on stdout, **always revealed**: it is meant for files |
| `vars backup <dir>` | Writes `vars-<UTC timestamp>.db` and `.key` into `<dir>`, both `0600`: see [Backup](#backup-and-recovery) |
| `vars render <application> <environment>` | The resolved variables of an application in an environment as an env file (`KEY='value'`, sorted, revealed): what `deploy.sh` writes to a private temporary file before each deploy |
| `vars render-platform [--acme]` | The `platform` scope (or `platform:acme`) as an env file, revealed: what `platform.sh` writes to private temporary files |
| `vars check [<application> <environment> \| --platform \| --usable]` | Integrity, schema version, that every value decrypts, that every reference resolves; applications and environments no longer in the catalog are warnings. References are errors for what this machine runs (an `<application>@<environment>` scope of its own, or an environment of the platform's `ENVIRONMENTS` the application deploys to) and warnings for the catalog's other pairs. With arguments, only what that deploy needs, strictly (`deploy.sh`). `--platform`: only the `platform` and `platform:acme` values (`platform.sh`). `--usable`: only that the store opens with its key and is intact (`ygg`). It opens the store read-write when you can write the secrets directory, which rolls back a write that crashed half-way. Exit 1 on any error |

In `ygg`'s menu, **Applications › `<application>` › `<environment>`** lists an application's
variables with the scope each comes from; select one to show its value, change it (hidden for a
secret, and where: this application and environment, every environment, or the shared scope), mark
it secret, remove it, or roll back one of its changes. **Variables and secrets** opens any scope the
same way and has every command below as a form ([cli.md](cli.md#variables-and-secrets-of-an-application)).
`ygg config <application> [<environment>]` opens that screen directly, or works on the env file
when the machine has no store.

Examples:

```bash
ygg vars set heimdall-api@production HEIMDALL_CORS_ALLOWED_ORIGINS=https://fortuna.example.com
ygg vars set heimdall-api@production DB_PASSWORD=-       # typed hidden
ygg vars history heimdall-api@production --limit 10
ygg vars rollback 42
```

### Exit status and environment

| Exit status | Meaning |
|---|---|
| `0` | Done |
| `1` | Refused or failed, with the reason on stderr as `vars: ...`: an unknown scope or key, a value the store refuses, a wrong or unreadable key, a check that found errors, a refused edit or import (nothing is written then) |
| `2` | A usage error (an unknown command or option), with the usage on stderr |

| Variable | Used for |
|---|---|
| `YGG_SECRETS_DIR` | The directory of `vars.db` and `vars.key` (default `/etc/yggdrasil`). On a Windows workstation, `$PWD/env` in your checkout |
| `EDITOR` | The editor of `vars edit` and of `ygg config`'s edit step (default `nano`) |
| `SUDO_USER`, `USER` | The user recorded in the history |

## Recipes

Day-to-day tasks, each with the exact commands. `<app>` and `<env>` stand for an application and an
environment of `catalog.yaml`, e.g. `heimdall-api` and `production`.

**Set up an application in an environment**

```bash
ygg setup <app> <env>          # both asked when left out
ygg setup <app> <env> --all    # the optional variables too
```

Menu: Applications › setup.

It lists the variables the application's Compose files read (the stack's own, or the checkout's
`docker-compose.yml`, then the overlays), says which are set and where each comes from, then asks
for each missing one. Enter accepts the proposal in brackets: a generated secret (never shown), a
host from the catalog and `DOMAIN`, a reference, or the Compose default. A secret is typed hidden;
an empty answer skips it. Set variables are offered only if you ask to review them, and a set one
is replaced only after it shows the old and the new value (masked for a secret) and you confirm.
A broken reference is asked for like a missing variable, and replaced only after the same
confirmation.
It writes only to `<app>@<env>`, through `ygg vars set` with the value on stdin, and ends with
what is still missing and the deploy command. Its proposals come from the application's
[description file](#description-files), when it has one.

**Find what is missing before a deploy does**

```bash
ygg setup --check                  # every application and environment of this host
ygg setup --check <app> [<env>]
```

It lists every required variable (read as `${NAME:?...}`) without a value, and every reference
whose target is missing. A pair whose service file is in a checkout that isn't there is reported
as unknown. In a terminal it then offers to set the missing ones. Exit status 0 when nothing is
missing, 1 when something still is or a pair is unknown (it can't vouch for variables it can't
list: clone the checkout, or deploy the application once).

**See what an application gets in an environment, and where each value comes from**

```bash
ygg vars list <app>@<env> --resolved
```

Menu: Applications › `<app>` › `<env>`.

Each line ends with its origin: `(app@env)`, `(app)`, `(env)` or `(ref → <app>:<KEY>)`.

**Add or change a setting, then apply it**

```bash
ygg vars set <app>@<env> LOG_LEVEL=Warning
ygg config <app> <env>          # then deploy it
```

Menu: the variable › Change value, or + Add a variable; then `d` to deploy.

Containers read their variables when they are created: a change reaches the application at its next
deploy (a redeploy from the menu, a Jenkins build, or `scripts/deploy.sh`).

**Add a secret without it appearing anywhere**

```bash
ygg vars set <app>@<env> SOME_API_KEY=-
```

Menu: Applications › `<app>` › `<env>` › + Add a variable.

It asks with echo off, so the value is in neither your shell history nor `ps`. It is masked in
`list`, `get` and `history` unless `--reveal`.

**Rotate heimdall-api's signing key without signing everyone out**

```bash
old=$(ygg vars get heimdall-api@production HEIMDALL_AUTH_SIGNING_KEY --reveal)
printf '%s\n' "$old" | ygg vars set heimdall-api@production HEIMDALL_AUTH_SIGNING_KEY_PREVIOUS=-
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 \
  | base64 -w0 | ygg vars set heimdall-api@production HEIMDALL_AUTH_SIGNING_KEY=-
unset old
```

Menu: the variable › Change value, and choose where.

Redeploy: the new key signs, and the old one stays published, so its tokens stay valid. Once a
token lifetime has passed (`HEIMDALL_AUTH_TOKEN_EXPIRATION_IN_SECONDS`, an hour by default, or
`HEIMDALL_APPLICATION_TOKEN_EXPIRATION_IN_SECONDS` if that is longer), clear the previous key
(`ygg vars set heimdall-api@production HEIMDALL_AUTH_SIGNING_KEY_PREVIOUS=`) and redeploy again.
fortuna-api needs no change: it reads the new public key from heimdall-api's key set
(`/.well-known/jwks.json`).

**Share one value between environments or applications**

```bash
ygg vars set @<env> TZ=America/Sao_Paulo            # every application in <env>
ygg vars set <app> DB_HOST=db                        # <app> in every environment
ygg vars unset <app>@<env> DB_HOST                   # drop the now-redundant copy
```

Menu: the variable › Change value, and choose where.

**Make one application follow another's value**

```bash
ygg vars set fortuna-api@<env> 'FORTUNA_AUTH_TOKEN_ISSUER=${ref:heimdall-api:HEIMDALL_AUTH_TOKEN_ISSUER}'
```

Menu: the variable › Change value, and choose where.

Single-quote the assignment, so your shell leaves `${ref:...}` alone.

**Edit many values at once**

```bash
ygg vars edit <app>@<env>
```

**Undo a change**

```bash
ygg vars history <app>@<env> --limit 10     # find its id
ygg vars rollback <id>
```

Menu: the variable › History › the change › Roll back.

**Write a scope back to a file** (to read it elsewhere, or to leave the store)

```bash
ygg vars export <app>@<env> > <app>.env && chmod 600 <app>.env
```

## Secrets and masking

**Every value is encrypted**, whatever its name, with Fernet (AES-128-CBC with an HMAC-SHA256) under
`vars.key`, so no value's protection depends on classifying it correctly. Variable names are stored
in clear, so they can be listed and searched.

The **secret flag** only governs display: `get`, `list`, `history` and `edit` show a secret as
`••••••` plus its last two characters (just `••••••` under 12 characters), unless you pass
`--reveal`. It is on by default when the name ends in `PASSWORD`, `PASSWD`, `PASS`, `PWD`, `SECRET`,
`TOKEN`, `KEY`, `CREDENTIAL` or `CREDENTIALS`, optionally followed by `_PREVIOUS`, or is
`CONNECTION_STRING` / `CONNECTIONSTRING` (the same rule as `ygg config`). `--secret` and
`--no-secret` override it, and the flag is kept when the value is updated or moved.

What encryption protects: a copy of the database on its own (a backup, a stray file). It does not
protect against root on the host, or the Jenkins agent, which reads the key to deploy (and already
controls Docker). `vars export` and the rendered files hold values in clear by design.

## Values the store refuses

Deploys and the platform get their variables as `KEY='value'` lines, single-quoted, which Compose
reads literally: `$`, `#`, `"`, `=`, backslashes and inner spaces reach the container as written,
and there is no `$$` escape. In return the store refuses, at `set`, `edit` and `import`:

| Refused | Why |
|---|---|
| A value containing a single quote `'` | It would end the quoted value |
| A value containing a line break | One variable is one line |
| A value starting or ending with whitespace | Parsers disagree about trimming it |
| A key not matching `[A-Za-z_][A-Za-z0-9_]*` | Not a valid variable name |
| At `import` and `edit`, a `$` other than `$$` in an unquoted or double-quoted value | Compose would have interpolated it; single-quote the value, or write `$$` |

Nothing is stored when one value in a command or edit is refused. For a password, use letters and
digits (`openssl rand -hex 16`), or any characters but `'`.

## Description files

`stacks/<application>.vars.yml` tells `ygg setup` what a prompt alone can't know. It is optional:
without one, each variable is asked for with its Compose default. Every field is optional:

```yaml
variables:
  MONETA_SECRETS_KEY:
    generate: base64:32
    hint: Encrypts Moneta's secrets at rest. Keep a copy in your password manager.
  MONETA_API_PUBLIC_URL:
    value: https://{host}
  MONETA_HEIMDALL_TOKEN_ISSUER:
    value: ${ref:heimdall-api:HEIMDALL_AUTH_TOKEN_ISSUER}
  ASPNETCORE_ENVIRONMENT:
    value: { development: Development, homologation: Staging, production: Production }
    ask: optional
```

| Field | Meaning |
|---|---|
| `value` | The proposal: a template (below), or a map from environment to template. An environment the map leaves out gets no proposal |
| `generate` | `base64:<bytes>` or `hex:<bytes>`, 16 to 128 bytes: fresh random bytes, stored as a secret and never shown. Not with `value` |
| `hint` | One line shown before the question, and again at the end when it is still missing |
| `secret` | `true` or `false`, over the name rule of [Secrets and masking](#secrets-and-masking) |
| `print` | `sha256`: print the stored value's SHA-256 (for a key whose hash goes elsewhere, as Hermes' clients) |
| `ask` | `optional`: walk this optional variable without `--all` |

| Placeholder | Becomes |
|---|---|
| `{host}` | The application's public host in the environment: its `host`, the environment's `hostSuffix`, its own catalog `domain` or else `DOMAIN` |
| `{host:<application>}` | Another application's public host in the same environment |
| `{environment}` | The environment's id |
| `{domain}` | The application's own catalog `domain`, else `DOMAIN` |
| `{generate:base64:<bytes>}`, `{generate:hex:<bytes>}` | Random bytes inside a longer value, such as a connection string's password |

A value that is exactly `${ref:<application>:<KEY>}` is stored as a [reference](#references), but
only when its target exists in that environment: otherwise `ygg setup` says which key is missing
where and asks for the value. Without `DOMAIN`, a host under it can't be proposed and the question
says so; an application with its own catalog `domain` doesn't need it.
The file is checked when it is read (an unknown field or placeholder, a variable no Compose file
reads, `generate` with `value`): `ygg setup` stops before asking anything and names the entry.
`scripts/test_ygg_setup.py` checks the shipped ones, Moneta's two among them.

## Moving to the store

On the host, once, for the files of [setup.md](setup.md) steps 9 to 11 or an existing installation.
Take a copy of `/etc/yggdrasil` first (`tar czf`), as for any upgrade.

1. **Create the store.** `ygg vars init` prints the key and waits for `saved`. Put it in
   your password manager first: without it nothing can be read again.
2. **Import the files.** `ygg vars import --all` reads `platform.env` into `platform`,
   `acme.env` into `platform:acme` and every `<environment>/<application>.env` into
   `<application>@<environment>`, then renames each imported file to `*.env.imported`. Running it
   again never overwrites a stored value, and only renames the files it imported. A file whose
   name is not an application of the catalog is left alone and reported. `--dir` reads another
   secrets directory. Every file is read and checked first, and one refused line (below) imports
   nothing.

   Values are stored as Compose read them: `PASSWORD=ab$$cd` (or `"ab$$cd"`) is stored as `ab$cd`,
   and a single-quoted `'ab$$cd'` as it is. A `$` that Compose would have replaced with another
   variable (`PASSWORD=ab$OTHER`, `${OTHER}`) is refused, naming the file, the line and the key:
   write `$$` for a literal `$`, or the value Compose actually used, and import again.
3. **Move shared values up.** After importing, it offers (`y/N` per key, or `--move-up yes|no` for
   all) to define a value once:
   - first in the **environment** layer: a key with the same value in every application imported
     for that environment, unless an application already has an `<application>` value for it;
   - then in the **application** layer: a key with the same value in every environment imported
     for that application.

   Only values identical in every scope imported in that run are offered. Each move is one
   transaction (set above, unset below) and keeps the secret flag. Typically `DB_HOST`, `DB_PORT`
   and a locale go to `@<environment>`.
4. **Use references** where one application must follow another's value, e.g. fortuna-api's
   `FORTUNA_AUTH_TOKEN_ISSUER` as `${ref:heimdall-api:HEIMDALL_AUTH_TOKEN_ISSUER}` in each
   environment ([References](#references)).
5. **Check.** `ygg vars check`. Compare what the platform will read with the file you
   imported: `ygg vars export platform | diff - /etc/yggdrasil/platform.env.imported`
   (the quoting may differ; the values must not).
6. **Restart the platform** to read it from the store: `scripts/platform.sh up`.
7. **Redeploy one application** (`ygg config <application> <environment>`, then
   apply, or a Jenkins build) and check it is healthy. Others follow at their next deploy.
8. **Delete the `*.env.imported` files** when you are satisfied. They hold the secrets in clear.

After step 2 the store is the only source; the `*.env.imported` files are ignored.

**On a Windows workstation** (the `local` environment), the same with the store inside your
checkout:

```bash
export YGG_SECRETS_DIR=$PWD/env
ygg vars init
ygg vars import --all
```

NTFS does not enforce the `0640` mode, so the files protect nothing against other accounts of that
machine. The repository's `.gitignore` keeps `env/vars.db`, `env/vars.key`, `env/locks/`, the
`*.env.imported` files and `vars-*.db` / `vars-*.key` backups out of git, but a file outside `env/`
is yours to protect.

## Backup and recovery

**Back up** the database and its key together, to a directory only you read (the menu offers
`~/yggdrasil-backups`):

```bash
ygg vars backup ~/yggdrasil-backups
```

It writes `vars-<UTC timestamp>.db` (a consistent copy, taken while the store is in use) and
`vars-<UTC timestamp>.key`, both `0600`.

On a Linux DevOps Server or a Linux Application Server (the [two servers](../README.md#concepts)), the item `vars` of
`backup.conf` takes this copy every night and sends it, with the other backups, to the other server
([hosts.md, Backups](hosts.md#7-backups-and-restore), which also says how to restore it). Elsewhere, a weekly cron
line as the store's owner, in `/etc/cron.d/yggdrasil-vars`:

```text
0 3 * * 0 ygg /opt/yggdrasil/scripts/ygg vars backup /home/ygg/yggdrasil-backups
```

Nothing installs it for you, and it stays on the machine. A backup next to the key is as sensitive as the store: keep copies
off the machine only where both are protected, and the key's own copy in your password manager.

**Check** at any time with `ygg vars check`. A bad key is found when the store is opened,
before anything is read or written, and every command stops with exit status 1:

| Key file | Message |
|---|---|
| Missing or unreadable | `vars: cannot read the key <dir>/vars.key: ...` |
| Not a key (damaged) | `vars: cannot read the key <dir>/vars.key: Fernet key must be 32 url-safe base64-encoded bytes.` |
| A valid key of another store | `vars: the key does not match this store: wrong or missing key (<dir>/vars.key)` |

**A write that crashed** (power loss, `kill -9`) leaves a `vars.db-journal` next to the database.
A read-only open can't roll it back, so the Jenkins agent and other readers fail with `attempt to
write a readonly database` until a writer has: run `ygg vars check` on the host as the
owner of the secrets directory (or root), which opens the store read-write and rolls it back.

**The store is unusable and the platform must start.** The last successful `platform.sh up` from
the store saved its rendered files in `<secrets>/last-good/` (mode `0600`, owned by whoever ran it). Start from them,
without opening the store:

```bash
scripts/platform.sh up --last-good
```

Every `platform.sh` command takes `--last-good` right after it, to read the platform without the
store: `platform.sh down --last-good`, `ps --last-good`, `logs --last-good <service>`,
`config --last-good`.

`ygg` stops with a clear message, carrying the check's errors, when the store can't be used
(`vars check --usable`: a lost or wrong key, a damaged file), and points to this.

**Restore a backup.** Stop writing, copy both files back with the secrets directory's owner, group
`docker` and mode `0640`, and check:

```bash
owner=$(stat -c %U /etc/yggdrasil)
sudo install -m 640 -o "$owner" -g docker <backup dir>/vars-<timestamp>.db  /etc/yggdrasil/vars.db
sudo install -m 640 -o "$owner" -g docker <backup dir>/vars-<timestamp>.key /etc/yggdrasil/vars.key
ygg vars check
```

**Lost key.** The values cannot be decrypted by anyone: restoring the key from your password
manager is the only fix. If it is gone and no backup has it, every secret must be entered again:
move `vars.db` and `vars.key` aside, `vars init`, and set the variables from their sources (the
`last-good` files hold the platform's values in clear, and a running container shows its own
environment with `docker inspect`).

**Leave the store.** `ygg vars export <scope> [--resolved] > file` writes any scope as
an env file, to use files again: delete `vars.db` and the scripts read the files as before.

## How deploys use it

- **`deploy.sh`**, when `vars.db` exists: runs `vars check <application> <environment>`, then
  renders the application's resolved variables as `KEY='value'` lines into a private directory
  (`/run/yggdrasil` when writable, as for root; else `$XDG_RUNTIME_DIR/yggdrasil` when that is a
  writable directory; else `${TMPDIR:-/tmp}/yggdrasil-$UID`; base directory `0700`, the file `0600`).
  `APP_ENV_FILE` and Compose's `--env-file` point at it, and the directory is removed when the script
  exits, whether the deploy succeeded or not. An application with no variables at all in that
  environment is not deployed, as a missing env file was not: `deploy.sh` stops and names
  `ygg config <application> <environment>`. The exception is an application whose Compose files read no
  variables of their own (no `env_file`, and no `${NAME}` but the ones `deploy.sh` sets: `APP_DIR`,
  `IMAGE_TAG`, `GIT_COMMIT`, `YGG_ENVIRONMENT`, `YGG_PUBLIC_HOST`, `YGG_PUBLIC_PATH`, `YGG_APEX_HOST`), as a
  static site's: there is nothing to configure, so it deploys with none, with or without a store. Without `vars.db` it reads
  `<secrets>/<environment>/<application>.env` with a one-line notice pointing here.
- **The deploy lock** is a file per application and environment,
  `<secrets>/locks/<application>-<environment>.lock`, created `0664` when missing and opened
  read-only. `platform.sh up` creates the `locks` directory (mode `700`, owned by the user running it, `ygg`)
  and the Jenkins agent mounts it read-write (its container root is that same user), so a hand
  deploy and the agent's wait for each other.
- **`platform.sh up`**, when `vars.db` exists: checks the platform's values (`vars check --platform`:
  an application's broken reference does not stop the platform), renders `platform.env` and
  `acme.env` the same way and hands them to Compose (Traefik's `env_file` follows
  `YGG_ACME_ENV_FILE`), then saves them in `<secrets>/last-good/`.
- **The Jenkins agent** mounts the secrets directory read-only: it opens the database read-only,
  reads the key, renders and deploys. It never writes the store. Upgrade the platform once
  (`platform.sh up`) so the agent has the `locks` mount and `python3-cryptography`.
- **Changes reach applications at their next deploy**: containers read their variables when
  created. `ygg config` offers to redeploy after an edit.
