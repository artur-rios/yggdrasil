# `ygg setup`: guided variables for an application — design

## Why

Setting an application's variables for a new environment means reading the stack files and
example env files, generating every secret by hand, typing each host name, remembering which
values are references, and then learning from a failed deploy which ones were missed. Doing
this for Moneta's homologation environment took many commands and two failed deploys.
`ygg setup` turns that into one guided run per application and environment. `ygg setup --check`
finds what is still missing before a deploy does.

## Goals

- `ygg setup [<application>] [<environment>]` asks for the application and the environment when
  they are left out, offering only the pairs this host runs (an environment of the host the
  application deploys to).
- Before it asks anything, it says which variables are already set, with where each value comes
  from (`app@env`, `app`, `@env`, or a reference), and which are missing.
- It walks the variables. A missing one is asked for. Before a set one is replaced, it shows the
  replacement (masked for a secret) and asks for confirmation. The default keeps the value.
- `ygg setup --check [<application>] [<environment>]` lists every required variable that has no
  usable value, for one pair or for every pair of this host. It then offers to configure the
  missing ones. Its exit status says whether anything is missing.
- It is generic. The list of variables comes from the stack files, as `host.sh`'s
  `create_env_file` already reads it. An optional **description** per application,
  `stacks/<application>.vars.yml`, adds what a prompt alone cannot know: a value to generate, a
  value to derive from the catalog, a reference, a value per environment, or a hint.
- Moneta's two descriptions (`moneta-api`, `moneta-ui`) ship with it, so production and
  development take one run each.

## Non-goals

- Acting on other systems: creating a database role, Heimdall's scope and application, or a
  Hermes client. The hints say what to do there.
- Deploying. It ends by printing the deploy command (`ygg deploy …`) and the Jenkins path.
- The menu (the TUI). The command is line-based, like `ygg add`; a menu entry can come later.
- Descriptions for applications other than Moneta's. Without one, an application gets plain
  prompts.
- Changing the store's format, `vars.py`'s commands, or how deploys read variables.

## Anti-goals

- A secret must never appear in a command line, a log, the terminal (unless asked), or the
  history in clear. Values reach the store through `vars.py set <scope> KEY=-` with the value on
  stdin, as the menu's variables screen already does.
- It must never overwrite a value without showing the replacement and getting a yes.
- It must never write to a shared scope (`<application>` or `@<environment>`). It writes only to
  `<application>@<environment>`, which overrides the shared layers for that pair.

## Approaches

1. **Stack files only.** Fully generic, with no upkeep. But it cannot generate a secret or derive
   a URL, so it saves little typing.
2. **Stack files plus an optional description per application.** *(Chosen by the owner.)*
   Generic by default; an application's description makes its run mostly automatic.
3. **The same metadata in `catalog.yaml`.** Dropped: Jenkins and the pipeline read the catalog,
   and it would grow by hundreds of lines nobody else reads.

## Design

### Which variables

For a pair, the variables are those read by the Compose files `deploy.sh` combines for it:

- the service file: `stacks/<id>.yml`, or, when there is none, the application's own
  `docker-compose.yml` in its checkout, `$YGG_APPS_DIR/<id>` (heimdall-api, hermes-api,
  fortuna-api and others define their service there);
- `stacks/<id>.<mode>.yml`;
- `stacks/<id>.<environment>.yml`.

When the service file is the checkout's and there is no checkout, the pair is reported as
**unknown** ("no checkout at …: can't list its variables"), never as "every variable set". Then:

- A variable read as `${NAME:?…}` in any of them is **required**. One read only as
  `${NAME:-default}` or `${NAME}` is **optional**, with that default.
- The variables `deploy.sh` sets itself are left out (`APP_DIR`, `APP_ENV_FILE`, `IMAGE_TAG`,
  `API_IMAGE_TAG`, `YGG_ENVIRONMENT`: `host.sh`'s `DEPLOY_VARIABLES`).
- `PUBLIC_HOST`, in a `proxy` environment for an application with a catalog `host`, is
  `<host><hostSuffix>.<DOMAIN>`, as `create_env_file` derives it.
- A doubled dollar sign before a brace is Compose's escape for a literal `$`, not a variable.
  `host.sh`'s grep reads the escaped `PGDATA` expansion in the proxy overlays as a variable
  `PGDATA` today.

There is one implementation of this rule, in Python. `host.sh`'s `create_env_file` (behind
`ygg add` and `ygg config`) calls it instead of its own grep, so the two can't drift, and it
gains the checkout's file and the escape fix. An empty `PGDATA=` already stored by the old grep
is harmless and left alone.

A variable counts as **set** when it resolves, through the store's layers and references
(`Store.resolve`), to a non-empty value. An empty value is missing: Compose's `:?` treats it the
same way, and `create_env_file` imports empty skeleton values. A reference whose target is
missing counts as missing, and names the target.

### The description file

`stacks/<application>.vars.yml` is optional. Each entry describes one variable; every field is
optional:

```yaml
# moneta-api: what `ygg setup` needs beyond the stack files (docs/variables.md, ygg setup).
variables:
  MONETA_SECRETS_KEY:
    generate: base64:32            # 32 random bytes, base64
    hint: The key secrets are encrypted with at rest. Keep a copy in your password manager.
  MONETA_SECRETS_KEY_VERSION:
    value: "1"
  MONETA_API_PUBLIC_URL:
    value: https://{host}          # this application's host in this environment
  MONETA_UI_BASE_URL:
    value: https://{host:moneta-ui}
  MONETA_HEIMDALL_BASE_URL:
    value: http://heimdall-api.{environment}:8080/
  MONETA_HEIMDALL_TOKEN_ISSUER:
    value: ${ref:heimdall-api:HEIMDALL_AUTH_TOKEN_ISSUER}
  ASPNETCORE_ENVIRONMENT:
    value: { development: Development, homologation: Staging, production: Production }
  MONETA_DATA_CONNECTIONSTRING:
    value: Host=db;Port=5432;Database=moneta;Username=moneta;Password={generate:hex:24}
    hint: Create the moneta role with this password at the first deploy (docs/hosts.md).
  MONETA_HEIMDALL_SCOPE_ID:
    hint: The id of Heimdall's Moneta scope in this environment (moneta-api's README, IR-22).
  MONETA_HERMES_API_KEY:
    generate: hex:32
    print: sha256                  # print the value's SHA-256 afterwards, for Hermes' client
```

The fields:

| Field | Meaning |
|---|---|
| `value` | The proposed value: a string, or a map from environment id to a string. It is a template (below). An environment the map doesn't name gets no proposal. |
| `generate` | Shorthand for `value: "{generate:<kind>:<bytes>}"`. `<kind>` is `base64` or `hex`; `<bytes>` is 16 to 128. |
| `hint` | One line shown above the prompt. |
| `secret` | `true` or `false`. Overrides the name rule (`vars.py`'s `is_secret_name`), which decides by default. A generated value is always secret. |
| `print` | `sha256`: after storing the value, print its SHA-256 hex digest. The digest is not a secret. |
| `ask` | `optional`: also walk this optional variable without `--all`. |

Template placeholders, written in braces so they can't be confused with Compose's `${…}` or the
store's `${ref:…}`:

| Placeholder | Becomes |
|---|---|
| `{host}` | This application's host in this environment: catalog `host` + `hostSuffix` + `.DOMAIN`. |
| `{host:<application>}` | Another application's host in this environment, the same way. |
| `{environment}` | The environment id. |
| `{domain}` | The host's `DOMAIN`. |
| `{generate:<kind>:<bytes>}` | Fresh random bytes from `secrets.token_bytes`, encoded. |

A value that is exactly `${ref:<application>:<KEY>}` is stored as written, and the store
resolves it, but only when its target resolves in that environment. The store refuses to
resolve a whole pair over one broken reference, which would fail every deploy of the
application. So when the target is missing, `ygg setup` doesn't propose the reference. It says
which key is missing where (for example, "heimdall-api has no HEIMDALL_AUTH_TOKEN_ISSUER in
production: its Compose default applies there"), and asks for the value like a variable without
a proposal. It never writes a reference it hasn't resolved.

The description is checked when it is read. These are errors that name the file and the entry,
and nothing is written:

- an unknown field, a wrong type, an unknown placeholder, or a `{host:<application>}` whose
  application has no `host`;
- a variable the stack files don't read;
- `generate` and `value` both given;
- a `value` map naming an environment the catalog doesn't have.

A test checks every shipped description against these rules.

The example above is a sketch. Moneta's shipped descriptions are written from its stack files,
`docs/examples/…/moneta-*.env.example` and moneta-api's README, and checked against what worked
in homologation.

### `ygg setup`

```text
$ ygg setup moneta-api production
moneta-api in production: 6 of 17 required variables set.

  set      MONETA_HERMES_API_KEY           ••••••07   (app@env)
  set      MONETA_HEIMDALL_TOKEN_ISSUER    heimdall   (ref → heimdall-api:HEIMDALL_AUTH_TOKEN_ISSUER)
  …
  missing  MONETA_SECRETS_KEY              will generate
  missing  MONETA_API_PUBLIC_URL           https://moneta-api.techcraftsmen.net
  missing  MONETA_HEIMDALL_SCOPE_ID        to ask
  …

Review the 6 set variables too? [y/N]
```

Then, in the stack files' order (required first, then the optional ones walked):

- **Missing, with a proposal**: `NAME [proposal]:`. Enter accepts it. A generated value is shown
  as `(generated)`, never in clear. A secret is typed hidden.
- **Missing, without a proposal**: the hint, then the prompt (hidden for a secret). Enter on an
  empty answer skips the variable, which stays missing. The summary at the end lists it.
- **Set** (only when the review was asked): `NAME is set (app@env): ••••••07. Replace it? [y/N]`.
  On yes, the new value is asked for like a missing one. Then the replacement is confirmed:
  `Replace ••••••07 with ••••••3a in moneta-api@production? [y/N]`. Values are masked for a
  secret and shown in clear otherwise. When the current value comes from a shared layer or a
  reference, the confirmation says so: "It comes from moneta-api (every environment); the new
  value overrides it in production only."
- Each value is written when it is accepted, with `vars.py set <app>@<env> NAME=- [--secret]`
  and the value on stdin, so the history records `set` as it does for the menu.
- After a value with `print: sha256`, its digest is printed.

At the end it prints what is still missing, any hints for steps outside the store, and the deploy
command. Ctrl-C stops the run. The values already written stay written, and the summary isn't
printed.

`--all` also walks the optional variables. Without it, only the required ones are walked, plus
the descriptions marked `ask: optional`.

Without a terminal, `ygg setup` refuses (exit 2) and points to `--check`.

### `ygg setup --check`

```text
$ ygg setup --check
moneta-api in production: 11 required variables missing
  MONETA_SECRETS_KEY, MONETA_API_PUBLIC_URL, …
moneta-ui in production: 2 required variables missing
  UI_HOST, MONETA_API_URL
heimdall-api, hermes-api, fortuna-api, …: every required variable set.

Configure the missing ones now? [Y/n]
```

- With no arguments it checks every pair this host runs; one argument narrows it to one
  application; two, to one pair.
- It checks the required variables only, plus unresolvable references in any variable.
- A yes runs `ygg setup`'s walk on each pair that has a gap, with only its missing variables.
- In a terminal, the offer follows the report. Without one (Jenkins, scripts) it only reports.
- Exit status: 0 when nothing is missing at the end, 1 when something still is, 2 for a usage
  error.

### Where the code lives

- `scripts/yggcli/setup.py`:
  - the variable list (the stack-file reading ported to Python);
  - the description reader and checker;
  - the template expansion;
  - the walk;
  - the check.

  It reads the store in-process, read-only (as `yggcli/variables.py` does), and writes through
  `vars.py set`.
- `yggcli/commands.py` gains the `setup` parser, and `yggcli/main.py` its dispatch. The command
  tree, help and completion pick it up as they do for the other commands.
- The questions use `host.sh`'s line prompts' Python equivalent (`yggcli/prompt.py`'s ask and
  confirm), with a hidden variant through `getpass`.

### Tests and docs

- `scripts/test_ygg_setup.py` uses a temporary store and catalog, as `test_vars.py` does. It
  covers:
  - the variable list: stacks, the checkout fallback, a missing checkout, escaped dollars;
  - `create_env_file` writing from the Python list;
  - each description error, and the shipped descriptions;
  - the template placeholders;
  - set, missing, empty and broken-reference detection, and a reference never proposed when its
    target is missing;
  - the walk: accept a proposal, skip, keep, replace with confirmation, refuse the confirmation,
    and a shared-layer override;
  - secrets never in `vars.py`'s arguments;
  - `--check`'s report, exit status and offer.
- `docs/variables.md` gains a recipe, and `docs/cli.md` the command.
- `CHANGELOG.md` gets an entry under [Unreleased].

## Left to the builder

- The exact wording of prompts and summaries, within the examples above.
- The internal structure of `setup.py`.
- How `host.sh` calls the Python list (a `yggcli` entry point that prints one name per line, with
  its default, is acceptable).
