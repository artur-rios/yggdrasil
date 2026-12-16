"""`ygg setup`: an application's variables in one environment, walked with proposals, and `ygg setup
--check`, what is missing on this host (docs/variables.md, "Set up an application").

The variables are the ones the Compose files deploy.sh combines read: the service file (stacks/<id>.yml,
else the checkout's docker-compose.yml), stacks/<id>.<mode>.yml and stacks/<id>.<environment>.yml.
A `${NAME:?...}` anywhere makes NAME required. `$${...}` is Compose's escape for a literal `$`."""

import dataclasses
import pathlib
import re

from . import context


class SetupError(Exception):
    """A description file, a pair or a store `ygg setup` can't work with; the message says which."""


# Set by scripts/deploy.sh itself: never asked for (host.sh's DEPLOY_VARIABLES).
DEPLOY_VARIABLES = frozenset({"APP_DIR", "APP_ENV_FILE", "IMAGE_TAG", "API_IMAGE_TAG", "YGG_ENVIRONMENT"})

# ${NAME}, ${NAME:-default}, ${NAME:?message}; not after another `$` (the escape).
READ = re.compile(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)(?::([-?])([^}]*))?\}")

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


def read_variables(paths, shown=str):
    """Every variable the files read, in the order they first appear."""
    found = {}
    for path in paths:
        for match in READ.finditer(pathlib.Path(path).read_text()):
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

    def host_of(application):
        cat_module = context.catalog_module()
        try:
            found = cat_module.public_host(ctx.catalog(), application, env, get_domain())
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
            return get_domain()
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
    elif var.default:
        shown = v.mask(var.default) if name_secret else var.default
        return Proposal(var.default, name_secret, shown)
    else:
        return none()

    reference = v.REFERENCE.match(template)
    if reference:
        target_app, target_key = reference[1], reference[2]
        target = layered(target_app, env).get(target_key)
        if target is None:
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
