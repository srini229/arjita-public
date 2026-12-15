"""The launcher's settings, without Qt: where opened designs are unpacked
("work_root", the working folders) and where the placer keeps the device cells
it generates ("primitive_cache").

Stored in ${XDG_CONFIG_HOME:-~/.config}/arjita/settings.json, a JSON object of
absolute folder paths, written atomically.  Each value is, in order: its
environment variable when set and not empty ($ARJITA_WORK_ROOT,
$ARJITA_PRIMITIVE_CACHE), else the file's, else the default
(~/.cache/arjita/work, ~/.cache/arjita/primitives -- the placer's own default,
bench/circuits/xschem_place.py _default_cache_dir).  A missing file means the
defaults; an unreadable or malformed one (or a value that is not an absolute
path) too, with one line through `warn` (default: stderr).

The placer reads only $ARJITA_PRIMITIVE_CACHE: the launcher passes the setting
to the xschem and KLayout it starts (child_env)."""
import json
import os
import sys

from . import format as fmt

KEYS = ("work_root", "primitive_cache")
ENV = {"work_root": "ARJITA_WORK_ROOT", "primitive_cache": "ARJITA_PRIMITIVE_CACHE"}
LABELS = {"work_root": "Working folders", "primitive_cache": "Primitive cache"}


def default(key):
    return os.path.join(os.path.expanduser("~"), ".cache", "arjita",
                        {"work_root": "work", "primitive_cache": "primitives"}[key])


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME")
    if not base or not os.path.isabs(base):
        base = os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "arjita", "settings.json")


def _stderr(msg):
    print(f"arjita: {msg}", file=sys.stderr)


def _read_raw(path):
    """The file's JSON object; {} when missing; ValueError/OSError otherwise."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def load(path=None, warn=None):
    """{key: absolute folder} of the settings the file holds (known keys only)."""
    path = path or config_path()
    warn = warn or _stderr
    try:
        raw = _read_raw(path)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        warn(f"settings file {path} is unreadable ({e}): using the defaults")
        return {}
    out = {}
    for k in KEYS:
        v = raw.get(k)
        if v is None or v == "":
            continue
        if isinstance(v, str) and os.path.isabs(v):
            out[k] = v
        else:
            warn(f"settings file {path}: {k} is not an absolute folder path ({v!r}): using the default")
    return out


def update(changes, path=None, warn=None):
    """Set (a path) or clear (None or "": back to the default) the keys in
    `changes`; every other entry of the file is kept (an unreadable file is
    replaced).  Atomic: a failure leaves the old file."""
    path = path or config_path()
    try:
        raw = _read_raw(path)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        (warn or _stderr)(f"settings file {path} is unreadable ({e}): replacing it")
        raw = {}
    for k, v in changes.items():
        if k not in KEYS:
            raise KeyError(k)
        if v:
            raw[k] = v
        else:
            raw.pop(k, None)
    fmt.write_atomic(path, (json.dumps(raw, indent=1, sort_keys=True) + "\n").encode())


def env_value(key, env=None):
    v = (os.environ if env is None else env).get(ENV[key])
    return v or None                                   # empty = unset, as the placer reads it


def resolve(key, stored=None, env=None, warn=None):
    """(value, source): source "env", "file" or "default"."""
    v = env_value(key, env)
    if v:
        return v, "env"
    stored = load(warn=warn) if stored is None else stored
    if stored.get(key):
        return stored[key], "file"
    return default(key), "default"


# this repository: <repo>/gui/arjita_bundle/settings.py -> <repo>
REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
# what the KLayout macros import from the router's bin/
_ROUTER_MODULES = ("klayout_autocomplete.py", "klayout_net_actions.py", "klayout_net_cache.py",
                   "gen_pwr_grid.py")


def _has(d, *rel):
    return bool(d) and all(os.path.isfile(os.path.join(d, r)) for r in rel)


# (variable, this repository's value, whether a value has what the tools need)
_REPO_VARS = (
    ("ARJITA_ROOT", lambda r: r,
     lambda d: _has(d, os.path.join("gui", "bin", "arjita"),
                    os.path.join("placer", "bench", "circuits", "arjita_link.py"),
                    *(os.path.join("router", "bin", m) for m in _ROUTER_MODULES))),
    ("SFP_ROOT", lambda r: os.path.join(r, "placer"),
     lambda d: _has(d, os.path.join("bench", "circuits", "arjita_link.py"),
                    os.path.join("bench", "circuits", "klayout_macros", "arjita_link_app.py"),
                    os.path.join("bench", "circuits", "klayout_macros", "eco_apply.py"))),
    ("HANAN_ROUTER_DIR", lambda r: os.path.join(r, "router"),
     lambda d: _has(d, *(os.path.join("bin", m) for m in _ROUTER_MODULES))),
    ("HANAN_LAYERS_JSON",
     lambda r: os.path.join(r, "placer", "bench", "primitives", "lib", "sky130.layers.json"),
     lambda f: bool(f) and os.path.isfile(f)),
)


def repo_env(env, root=REPO_ROOT, warn=None):
    """`env` (changed in place, and returned) with this Arjita repository's
    paths for $ARJITA_ROOT, $SFP_ROOT, $HANAN_ROUTER_DIR and $HANAN_LAYERS_JSON,
    as env.sh sets them: an unset variable is set; one naming a path that lacks
    what this repository's tools need (an older checkout: e.g. a router whose
    bin/ has no klayout_net_cache.py) is replaced, and `warn` gets one line
    naming each; one naming a complete path (the user's own choice) is kept.
    Nothing changes when `root` is not a unified repository (the launcher
    installed on its own)."""
    if not _has(root, os.path.join("router", "bin", _ROUTER_MODULES[0]),
                os.path.join("placer", "bench", "circuits", "arjita_link.py")):
        return env
    replaced = []
    for var, mine, ok in _REPO_VARS:
        want = mine(root)
        have = env.get(var)
        if not ok(want) or (have and ok(have)):
            continue
        if have:
            replaced.append(f"${var}={have} -> {want}")
        env[var] = want
    if replaced and warn is not None:
        warn("tools' environment: " + "; ".join(replaced)
             + " (the inherited paths lack this Arjita's files)")
    return env


def child_env(base=None, stored=None, warn=None, note=None):
    """The environment for the tools the launcher starts: `base` (default: the
    launcher's own) plus $ARJITA_PRIMITIVE_CACHE from the settings file when
    the environment does not set it, and this repository's paths (repo_env;
    `note`, else `warn`, hears of a replaced inherited value)."""
    env = dict(os.environ if base is None else base)
    value, source = resolve("primitive_cache", stored=stored, env=env, warn=warn)
    if source == "file":
        env[ENV["primitive_cache"]] = value
    return repo_env(env, warn=note if note is not None else warn)


def check_folder(path):
    """None when `path` is (now) a writable folder -- it is created if missing
    -- else why not."""
    if not path or not os.path.isabs(path):
        return f"{path!r} is not an absolute path"
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        return f"cannot create {path}: {e.strerror or e}"
    if not os.path.isdir(path):
        return f"{path} is not a folder"
    if not os.access(path, os.W_OK | os.X_OK):
        return f"{path} is not writable"
    return None


def overlaps(a, b):
    """True when folder `a` is `b`, inside it, or contains it (real paths)."""
    a, b = os.path.realpath(a), os.path.realpath(b)
    try:
        common = os.path.commonpath([a, b])
    except ValueError:
        return False
    return common in (a, b)
