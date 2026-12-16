"""`ygg setup`: an application's variables in one environment, walked with proposals, and `ygg setup
--check`, what is missing on this host (docs/variables.md, "Set up an application").

The variables are the ones the Compose files deploy.sh combines read: the service file (stacks/<id>.yml,
else the checkout's docker-compose.yml), stacks/<id>.<mode>.yml and stacks/<id>.<environment>.yml.
A `${NAME:?...}` anywhere makes NAME required. `$${...}` is Compose's escape for a literal `$`."""

import dataclasses
import getpass
import hashlib
import os
import pathlib
import re
import subprocess
import sys

from . import context


class SetupError(Exception):
    """A description file, a pair or a store `ygg setup` can't work with; the message says which."""


# Set by scripts/deploy.sh itself, whatever the env file says: never asked for (deploy.sh exports them,
# and its reads_own_variables lists them).
DEPLOY_VARIABLES = frozenset({"APP_DIR", "APP_ENV_FILE", "IMAGE_TAG", "API_IMAGE_TAG", "YGG_ENVIRONMENT",
                              "YGG_PUBLIC_HOST", "YGG_PUBLIC_PATH", "YGG_APEX_HOST", "GIT_COMMIT"})

# ${NAME}, ${NAME:-default}, ${NAME:?message}; not after another `$` (the escape).
READ = re.compile(r"\$\$|\$\{([A-Za-z_][A-Za-z0-9_]*)(?::([-?])([^}]*))?\}")

# A description's template placeholders (docs/variables.md, "Description files").
PLACEHOLDER = re.compile(r"\{(host(?::([a-z0-9]+(?:-[a-z0-9]+)*))?|environment|domain|generate:(base64|hex):(\d+))\}")
BRACES = re.compile(r"\{[^{}]*\}")
FIELDS = {"value", "generate", "hint", "secret", "print", "ask"}
GENERATE = re.compile(r"^(base64|hex):(\d+)$")
GENERATE_BYTES = range(16, 129)


@dataclasses.dataclass
class Var:
    name: str
    required: bool
    default: str
    files: tuple


@dataclasses.dataclass
class VarList:
    variables: list
    complete: bool
    missing_checkout: pathlib.Path | None


def compose_files(ctx, app, env):
    """The Compose files deploy.sh would combine for the pair, as they exist, and the checkout whose
    docker-compose.yml was needed but is missing (None when nothing is missing)."""
    stacks = ctx.root / "stacks"
    files, missing = [], None
    service = stacks / f"{app}.yml"
    if service.is_file():
        files.append(service)
    else:
        own = ctx.apps_dir / app / "docker-compose.yml"
        if own.is_file():
            files.append(own)
        else:
            missing = ctx.apps_dir / app
    mode = ctx.app_options(app, env).get("mode")
    for name in (f"{app}.{mode}.yml", f"{app}.{env}.yml"):
        if (stacks / name).is_file():
            files.append(stacks / name)
    return files, missing


def _shown_path(ctx, path):
    try:
        return str(path.relative_to(ctx.root))
    except ValueError:
        return str(path)


def _scalars(path):
    """The text of every key and value in a Compose file, in document order: what Compose
    interpolates, so comments are left out. Nodes, not objects, so tags such as !reset stay text."""
    import yaml

    seen = set()

    def visit(node):
        if id(node) in seen:
            return
        seen.add(id(node))
        if isinstance(node, yaml.ScalarNode):
            yield node.value
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                yield from visit(item)
        elif isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                yield from visit(key)
                yield from visit(value)

    for document in yaml.compose_all(pathlib.Path(path).read_text()):
        if document is not None:
            yield from visit(document)


def read_variables(paths, shown=str):
    """Every variable the files read, in the order they first appear. A doubled dollar is Compose's
    escape: before a brace it reads no variable, and before an escaped-then-real one it reads it."""
    found = {}
    for path in paths:
        matches = (match for text in _scalars(path) for match in READ.finditer(text))
        for match in matches:
            if not match[1]:
                continue  # an escaped dollar
            name, operator, rest = match[1], match[2], match[3] or ""
            var = found.setdefault(name, Var(name, False, "", ()))
            if operator == "?":
                var.required = True
            elif operator == "-" and not var.default:
                var.default = rest
            where = shown(path)
            if where not in var.files:
                var.files += (where,)
    return list(found.values())


def stack_variables(ctx, app, env):
    files, missing = compose_files(ctx, app, env)
    variables = [var for var in read_variables(files, lambda path: _shown_path(ctx, path))
                 if var.name not in DEPLOY_VARIABLES]
    return VarList(variables, missing is None, missing)


def public_host(ctx, app, env):
    """The application's public host in the environment ('' when it has none or DOMAIN is unset)."""
    return context.catalog_module().public_host(ctx.catalog(), app, env, ctx.platform_value("DOMAIN"))


@dataclasses.dataclass
class Description:
    name: str
    value: object = None
    generate: str | None = None
    hint: str = ""
    secret: bool | None = None
    print: str | None = None
    ask_optional: bool = False


def description_path(ctx, app):
    return ctx.root / "stacks" / f"{app}.vars.yml"


def _check_template(ctx, text, refuse):
    """Refuses a template whose braces aren't all known placeholders. A value that is exactly a
    reference (${ref:<application>:<KEY>}) is the store's, and has no placeholders."""
    if context.vars_module().REFERENCE.match(text):
        return
    for braces in BRACES.finditer(text):
        match = PLACEHOLDER.fullmatch(braces[0])
        if not match:
            refuse(f"unknown placeholder {braces[0]}")
        elif match[2]:
            cat_module = context.catalog_module()
            try:
                other = cat_module.application(ctx.catalog(), match[2])
            except (cat_module.CatalogError, KeyError):
                refuse(f"{braces[0]}: {match[2]} is not an application of catalog.yaml")
            if not (other.get("host") or other.get("apex")):
                refuse(f"{braces[0]}: {match[2]} has no host in catalog.yaml")
        elif match[4] and int(match[4]) not in GENERATE_BYTES:
            refuse(f"{braces[0]}: generate takes 16 to 128 bytes")


def load_description(ctx, app, var_list, path=None):
    """The application's description, stacks/<app>.vars.yml, checked: name -> Description ({} when
    there is no file). Raises SetupError naming the file and the entry."""
    import yaml
    path = pathlib.Path(path) if path else description_path(ctx, app)
    if not path.is_file():
        return {}
    shown = _shown_path(ctx, path)
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as error:
        raise SetupError(f"{shown}: not YAML: {error}") from None
    entries = data.get("variables") if isinstance(data, dict) else None
    if not isinstance(entries, dict) or set(data) - {"variables"}:
        raise SetupError(f"{shown}: expected one mapping, variables: {{NAME: {{...}}}}")
    listed = {var.name for var in var_list.variables}
    environments = set(ctx.environments())
    found = {}
    for name, fields in entries.items():
        def refuse(reason, name=name):
            raise SetupError(f"{shown}: {name}: {reason}")
        fields = fields or {}
        if not isinstance(fields, dict):
            refuse("expected a mapping of fields")
        unknown = set(fields) - FIELDS
        if unknown:
            refuse(f"unknown field {', '.join(sorted(unknown))} (known: {', '.join(sorted(FIELDS))})")
        if var_list.complete and name not in listed:
            refuse("no Compose file of this application reads it")
        if "generate" in fields and "value" in fields:
            refuse("give generate or value, not both")
        value = fields.get("value")
        if isinstance(value, dict):
            stray = set(value) - environments
            if stray:
                refuse(f"value names environments catalog.yaml doesn't have: {', '.join(sorted(stray))}")
            texts = list(value.values())
        elif value is None:
            texts = []
        else:
            texts = [value]
        for text in texts:
            if not isinstance(text, (str, int, float, bool)):
                refuse("a value is a string, or a map from environment to string")
            _check_template(ctx, str(text), refuse)
        generate = fields.get("generate")
        if generate is not None:
            match = GENERATE.match(str(generate))
            if not match:
                refuse("generate is base64:<bytes> or hex:<bytes>")
            if int(match[2]) not in GENERATE_BYTES:
                refuse("generate takes 16 to 128 bytes")
        if "secret" in fields and not isinstance(fields["secret"], bool):
            refuse("secret is true or false")
        if fields.get("secret") is False and (generate is not None or "{generate:" in "".join(map(str, texts))):
            refuse("a generated value is always secret: leave secret out")
        if fields.get("print") not in (None, "sha256"):
            refuse("print takes only sha256")
        if fields.get("ask") not in (None, "optional"):
            refuse("ask takes only optional")
        if isinstance(value, dict):
            value = {env: str(text) for env, text in value.items()}
        elif value is not None:
            value = str(value)
        found[name] = Description(name, value, generate, str(fields.get("hint") or ""), fields.get("secret"),
                                  fields.get("print"), fields.get("ask") == "optional")
    return found


@dataclasses.dataclass
class Proposal:
    value: str | None
    secret: bool
    shown: str
    note: str = ""


def _generated(kind, size):
    import base64
    import secrets
    data = secrets.token_bytes(int(size))
    return base64.b64encode(data).decode() if kind == "base64" else data.hex()


def _expand(ctx, app, env, template):
    """(value, generated, note): the template with its placeholders filled, or (None, False, why)."""
    generated = False
    domain = None

    def get_domain():
        nonlocal domain
        if domain is None:
            domain = ctx.platform_value("DOMAIN")
        if not domain:
            raise SetupError("DOMAIN isn't set in the platform scope (ygg vars set platform DOMAIN=...)")
        return domain

    def own_domain(application):
        # An application with its own catalog domain needs no platform DOMAIN.
        cat_module = context.catalog_module()
        try:
            return cat_module.application(ctx.catalog(), application).get("domain") or ""
        except cat_module.CatalogError as error:
            raise SetupError(str(error)) from None

    def host_of(application):
        cat_module = context.catalog_module()
        default = "" if own_domain(application) else get_domain()
        try:
            found = cat_module.public_host(ctx.catalog(), application, env, default)
        except cat_module.CatalogError as error:
            raise SetupError(str(error)) from None
        if not found:
            raise SetupError(f"{application} has no public host in {env}")
        return found

    def fill(match):
        nonlocal generated
        word = match[1]
        if word == "environment":
            return env
        if word == "domain":
            return own_domain(app) or get_domain()
        if match[3]:
            generated = True
            return _generated(match[3], match[4])
        return host_of(match[2] or app)

    try:
        return PLACEHOLDER.sub(fill, template), generated, ""
    except SetupError as error:
        return None, False, str(error)


def propose(ctx, app, env, var, desc, layered):
    """What `ygg setup` proposes for one variable of the pair. `layered(app, env)` is the store's
    Store.layered, which says whether a reference's target exists."""
    v = context.vars_module()
    name_secret = desc.secret if desc and desc.secret is not None else v.is_secret_name(var.name)

    def none(note=""):
        return Proposal(None, name_secret, "", note)

    if desc and desc.generate:
        template = "{generate:%s}" % desc.generate
    elif desc and isinstance(desc.value, dict):
        template = desc.value.get(env)
        if template is None:
            return none(f"the description has no value for {env}")
    elif desc and desc.value is not None:
        template = desc.value
    elif var.name == "PUBLIC_HOST":
        template = "{host}"
    elif var.default and not var.required:
        return none(f"Compose's default, {var.default}, applies while it is unset")
    elif var.default:
        shown = v.mask(var.default) if name_secret else var.default
        return Proposal(var.default, name_secret, shown)
    else:
        return none()

    reference = v.REFERENCE.match(template)
    if reference:
        target_app, target_key = reference[1], reference[2]
        target = layered(target_app, env).get(target_key)
        if target is None or not target[0]:
            return none(f"{target_app} has no {target_key} in {env}: set it there, or type the value")
        if v.REFERENCE.match(target[0]):
            return none(f"{target_app}'s {target_key} in {env} is itself a reference")
        secret = name_secret or target[2]
        shown = v.mask(target[0]) if secret else target[0]
        return Proposal(template, secret, f"{shown} (ref → {target_app}:{target_key})")

    value, generated, note = _expand(ctx, app, env, template)
    if value is None:
        return none(note)
    secret = desc.secret if desc and desc.secret is not None else (generated or name_secret)
    shown = "(generated)" if generated else (v.mask(value) if secret else value)
    return Proposal(value, secret, shown)


# ---- What is set, and the walk ------------------------------------------------------------------

@dataclasses.dataclass
class Row:
    var: Var
    state: str      # set, missing, or broken (a reference whose target is missing)
    origin: str     # app@env, app, env, ref → <app>:<KEY>; "" when missing
    shown: str      # the value as the summary shows it: masked for a secret
    secret: bool = False
    stored: str = ""  # broken only: the reference as stored, and the layer it is stored in
    layer: str = ""


def status(ctx, app, env, store, var_list):
    """Each listed variable of the pair: set, missing or broken. References are followed one by one,
    so one broken reference doesn't hide the others (Store.resolve raises for the whole pair)."""
    v = context.vars_module()
    layered = store.layered(app, env)
    rows = []
    for var in var_list.variables:
        found = layered.get(var.name)
        if found is None:
            rows.append(Row(var, "missing", "", ""))
            continue
        value, origin, secret = found
        reference = v.REFERENCE.match(value)
        if reference:
            target = store.layered(reference[1], env).get(reference[2])
            layer, origin = origin, f"ref → {reference[1]}:{reference[2]}"
            if target is None or v.REFERENCE.match(target[0]):
                rows.append(Row(var, "broken", origin, f"{reference[1]} has no {reference[2]} in {env}",
                                stored=value, layer=layer))
                continue
            value, secret = target[0], secret or target[2]
        if not value:
            rows.append(Row(var, "missing", origin, ""))
            continue
        rows.append(Row(var, "set", origin, v.mask(value) if secret else value, secret))
    return rows


class Prompts:
    """The terminal's questions. Tests pass their own with the same four methods."""

    def say(self, text):
        print(text)

    def ask(self, question, default=""):
        answer = input(f"{question}{f' [{default}]' if default else ''}: ").strip()
        return answer or default

    def ask_hidden(self, question):
        return getpass.getpass(f"{question}: ").strip()

    def confirm(self, question, default=False):
        answer = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
        return default if not answer else answer in ("y", "yes")


def write(ctx, app, env, key, value, secret):
    """Stores one value in <app>@<env> through `vars.py set KEY=-`, the value on stdin, never in the
    arguments. (ok, the reason when not ok)."""
    v = context.vars_module()
    try:
        v.validate_entry(f"app:{app}@{env}", key, value)
    except v.VarsError as error:
        return False, f"vars: {error}"
    result = subprocess.run(
        [sys.executable, str(ctx.scripts / "vars.py"), "set", f"{app}@{env}", f"{key}=-",
         "--secret" if secret else "--no-secret"],
        input=value + "\n", capture_output=True, text=True, env=dict(os.environ, YGG_SECRETS_DIR=str(ctx.secrets)))
    return result.returncode == 0, result.stderr.strip()


def _origin_text(origin, app, env):
    return {"app@env": f"{app}@{env}", "app": f"{app} (every environment)",
            "env": f"@{env} (every application in {env})"}.get(origin, origin)


def _walked(var_list, descriptions, include_optional):
    """The variables to walk: required ones, then optional ones when asked (--all, or ask: optional),
    each group in the description's order first, then in the order the Compose files read them."""
    rank = {name: index for index, name in enumerate(descriptions)}
    chosen = [var for var in var_list.variables
              if var.required or include_optional or (descriptions.get(var.name) and descriptions[var.name].ask_optional)]
    return sorted(chosen, key=lambda var: (not var.required, rank.get(var.name, len(rank))))


def walk(ctx, app, env, prompts, *, review_set=None, include_optional=False, only_missing=False, writer=write):
    """Walks the pair's variables: says what is set and missing, asks for each missing one, and, when
    asked to review, offers to replace each set one, confirming the replacement. Returns how many
    required variables are still missing."""
    var_list = stack_variables(ctx, app, env)
    descriptions = load_description(ctx, app, var_list)
    v = context.vars_module()
    if not var_list.complete:
        prompts.say(f"No checkout at {var_list.missing_checkout}: only the overlays' variables can be listed "
                    f"(clone it, or deploy {app} once, to see all of them).")
    walked = _walked(var_list, descriptions, include_optional)
    with ctx.store() as store:
        rows = {row.var.name: row for row in status(ctx, app, env, store, var_list)}

        def layered(application, environment):
            # A store of its own each time: proposals are also made after this block has closed it.
            with ctx.store() as fresh:
                return fresh.layered(application, environment)

        def proposal_for(var):
            return propose(ctx, app, env, var, descriptions.get(var.name), layered)

        required = [var for var in var_list.variables if var.required]
        set_count = sum(1 for var in required if rows[var.name].state == "set")
        prompts.say(f"{app} in {env}: {set_count} of {len(required)} required variables set.")
        prompts.say("")
        proposals = {}
        for var in walked:
            row = rows[var.name]
            if row.state == "set":
                prompts.say(f"  set      {var.name}  {row.shown}  ({row.origin})")
                continue
            proposals[var.name] = proposal_for(var)
            plan = proposals[var.name].shown or "to ask"
            if row.state == "broken":
                plan = f"{row.shown}; {plan}"
            prompts.say(f"  {row.state:<8} {var.name}  {plan}")
        prompts.say("")

    set_rows = [rows[var.name] for var in walked if rows[var.name].state == "set"]
    review = False
    if set_rows and not only_missing:
        review = review_set if review_set is not None else prompts.confirm(
            f"Review the {len(set_rows)} set variable{'s' if len(set_rows) != 1 else ''} too?", False)

    notes = []

    def ask_value(var, proposal):
        desc = descriptions.get(var.name)
        if desc and desc.hint:
            prompts.say(f"  {desc.hint}")
        if proposal.note:
            prompts.say(f"  {proposal.note}")
        if proposal.secret:
            if proposal.value:
                answer = prompts.ask_hidden(f"{var.name} [{proposal.shown}] (hidden; Enter accepts)")
            else:
                answer = prompts.ask_hidden(f"{var.name} (hidden; Enter skips)")
            return answer or proposal.value or ""
        question = var.name if proposal.value else f"{var.name} (Enter skips)"
        return prompts.ask(question, default=proposal.value or "")

    def store_value(var, value, secret):
        ok, reason = writer(ctx, app, env, var.name, value, secret)
        if not ok:
            prompts.say(f"  Not stored: {reason}")
            return False
        desc = descriptions.get(var.name)
        if desc and desc.print == "sha256":
            prompts.say(f"  {var.name}'s SHA-256: {hashlib.sha256(value.encode()).hexdigest()}")
        if desc and desc.hint:
            notes.append(f"{var.name}: {desc.hint}")
        return True

    def confirm_replacement(old_shown, layer, value, secret):
        new_shown = v.mask(value) if secret else value
        question = f"Replace {old_shown} with {new_shown} in {app}@{env}?"
        if layer != "app@env":
            question += (f" It comes from {_origin_text(layer, app, env)}; the new value overrides it in "
                         f"{env} only.")
        return prompts.confirm(question, False)

    for var in walked:
        row = rows[var.name]
        if row.state == "set":
            if not review:
                continue
            if not prompts.confirm(f"{var.name} is set ({row.origin}): {row.shown}. Replace it?", False):
                continue
            proposal = proposal_for(var)
            if proposal.shown == "(generated)":
                # A new key or password replacing one in use loses what it protects: never proposed.
                proposal = Proposal(None, True, "", "type the new value, or press Enter to keep the current one")
            proposal = dataclasses.replace(proposal, secret=proposal.secret or row.secret)
            while True:
                value = ask_value(var, proposal)
                if not value:
                    break
                if not confirm_replacement(row.shown, row.origin, value, proposal.secret):
                    break
                if store_value(var, value, proposal.secret):
                    break
                proposal = Proposal(None, proposal.secret, "")
            continue
        proposal = proposals.get(var.name) or proposal_for(var)
        while True:
            value = ask_value(var, proposal)
            if not value:
                break
            if row.state == "broken" and not confirm_replacement(row.stored, row.layer, value, proposal.secret):
                break
            if store_value(var, value, proposal.secret):
                break
            proposal = Proposal(None, proposal.secret, "")

    with ctx.store() as store:
        final = status(ctx, app, env, store, var_list)
    missing = [row.var.name for row in final if row.var.required and row.state != "set"]
    prompts.say("")
    if missing:
        prompts.say(f"Still missing in {app}@{env}: {', '.join(missing)}")
        for name in missing:
            desc = descriptions.get(name)
            if desc and desc.hint:
                prompts.say(f"  {name}: {desc.hint}")
    else:
        prompts.say(f"Every required variable of {app} in {env} is set.")
    for note in notes:
        prompts.say(f"  {note}")
    prompts.say(f"Deploy to apply them: ygg deploy {env} {app} (or run its Jenkins job).")
    return len(missing)


# ---- The command ---------------------------------------------------------------------------------

def check(ctx, app=None, env=None):
    """[(app, env, var_list, rows)] for every pair of this host (or the one named) whose list is
    incomplete or that has a required variable not set, or any broken reference."""
    found = []
    apps = [app] if app else ctx.host_applications()
    with ctx.store() as store:
        for application in apps:
            for environment in ([env] if env else ctx.app_host_environments(application)):
                var_list = stack_variables(ctx, application, environment)
                rows = status(ctx, application, environment, store, var_list)
                gaps = [row for row in rows if row.state == "broken" or (row.var.required and row.state != "set")]
                if gaps or not var_list.complete:
                    found.append((application, environment, var_list, gaps))
    return found


def _report(prompts, gaps, checked):
    for app, env, var_list, rows in gaps:
        if not var_list.complete:
            prompts.say(f"{app} in {env}: unknown: no checkout at {var_list.missing_checkout}, so its own "
                        "variables can't be listed")
        if rows:
            prompts.say(f"{app} in {env}: {len(rows)} variable{'s' if len(rows) != 1 else ''} missing or broken")
            prompts.say("  " + ", ".join(row.var.name for row in rows))
    complete = sorted({app for app, _ in checked} - {app for app, _, _, _ in gaps})
    if complete:
        prompts.say(f"{', '.join(complete)}: every required variable set.")


def _pairs(ctx):
    return [(app, env) for app in ctx.host_applications() for env in ctx.app_host_environments(app)]


def _choose(prompts, question, options):
    while True:
        answer = prompts.ask(f"{question} ({', '.join(options)})")
        if answer in options:
            return answer
        if not answer:
            raise SetupError("nothing chosen")
        prompts.say(f"  '{answer}' is not one of them")


def run(ctx, args, prompts=None, interactive=None):
    """`ygg setup` and `ygg setup --check`. Exit status: 0 nothing missing, 1 something still is, 2 a
    usage error, no terminal (setup) or no store."""
    prompts = prompts or Prompts()
    interactive = sys.stdin.isatty() and sys.stdout.isatty() if interactive is None else interactive
    if not ctx.has_store():
        print(f"ygg setup: no variables store here ({ctx.secrets}/vars.db): create it with ygg vars init "
              "(docs/variables.md)", file=sys.stderr)
        return 2
    pairs = _pairs(ctx)
    try:
        if args.application and args.environment and (args.application, args.environment) not in pairs:
            raise SetupError(f"{args.application} in {args.environment} isn't deployed on this host. Its pairs: "
                             + ("; ".join(f"{app} in {env}" for app, env in pairs) or "none"))
        if args.application and args.application not in {app for app, _ in pairs}:
            raise SetupError(f"{args.application} isn't deployed on this host: one of "
                             + ", ".join(sorted({app for app, _ in pairs})))
        if args.check:
            checked = [(app, env) for app, env in pairs
                       if (not args.application or app == args.application)
                       and (not args.environment or env == args.environment)]
            gaps = check(ctx, args.application, args.environment)
            _report(prompts, gaps, checked)
            if not gaps:
                return 0
            if not interactive or not prompts.confirm("Configure the missing ones now?", True):
                return 1
            for app, env, _, _ in gaps:
                prompts.say("")
                walk(ctx, app, env, prompts, only_missing=True, include_optional=args.all)
            return 1 if check(ctx, args.application, args.environment) else 0
        if not interactive:
            print("ygg setup asks questions: run it in a terminal, or use ygg setup --check to report what is "
                  "missing", file=sys.stderr)
            return 2
        app = args.application or _choose(prompts, "Application", sorted({app for app, _ in pairs}))
        env = args.environment or _choose(prompts, "Environment", [env for a, env in pairs if a == app])
        missing = walk(ctx, app, env, prompts, include_optional=args.all)
        return 1 if missing else 0
    except (SetupError, context.vars_module().VarsError) as error:
        print(f"ygg setup: {error}", file=sys.stderr)
        return 2
    except EOFError:
        print(file=sys.stderr)
        return 130
