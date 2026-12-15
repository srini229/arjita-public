"""One .arjita file: a zip whose first member is `mimetype` (stored), then
manifest.json, then the cell's members in their native formats."""
import hashlib
import io
import itertools
import json
import os
import re
import zipfile
import zlib

FORMAT = 1
MIMETYPE = "application/x-arjita"
REF_SUFFIX = ".arjita-ref"
_TMP = itertools.count()
_DRIVE = re.compile(r"^[A-Za-z]:")


class FormatError(Exception):
    pass


def unsafe_path(p):
    """Why the relative bundle path `p` is not safe, or None. `..` is checked
    by the caller where it is allowed (child paths)."""
    if not isinstance(p, str) or not p:
        return "empty"
    if "\\" in p:
        return "contains a backslash"
    if p.startswith("/"):
        return "is absolute"
    if _DRIVE.match(p):
        return "has a drive letter"
    if "\0" in p:
        return "contains a NUL"
    return None


def reserved(rel, cells=(), carried=()):
    """Why the working-folder path `rel` must not be written from a bundle
    member (an extras/ member at `rel`, a side-by-side member at its basename),
    or None.  Compared case-insensitively.  `cells`: every cell of the tree
    (<cell>.oas is the layout unpack writes); `carried`: the top-level names
    the side-by-side members take."""
    low = rel.lower()
    parts = low.split("/")
    base = parts[-1]
    if "arjita_work" in parts:
        return "the placer's working folder"
    if base == "xschemrc":
        return "xschem would run it on start"
    if base == ".arjita-session.json" or base.endswith(".arjita.json"):
        return "the launcher's or the link's own file"
    if low == "floorplan.json":
        return "the merged floorplan"
    if base in {c.lower() + ".oas" for c in cells}:
        return "a cell's layout"
    if parts[0] in {c.lower() for c in carried}:
        return "a schematic or symbol of the design"
    return None


def extra_problem(rel, cells=(), carried=()):
    """Why `rel` (relative to the design folder, "/"-separated) cannot travel
    as an extras/ member, or None.  pack skips what this refuses, unpack
    refuses it: a packed bundle always unpacks."""
    why = unsafe_path(rel)
    if why is None and any(c in ("", ".", "..") for c in rel.split("/")):
        why = "has an empty, '.' or '..' component"
    if why is None and any(c.startswith(".") for c in rel.split("/")):
        why = "is hidden (a component starts with '.')"
    if why is None:
        try:
            rel.encode("utf-8")
        except UnicodeEncodeError:
            why = "is not valid UTF-8"
    return why or reserved(rel, cells, carried)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def write_atomic(path, data):
    """`data` to `path` via a temporary file in the same folder and a rename:
    a failure leaves the old file as it was and no temporary behind."""
    path = os.fspath(path)
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".tmp-{os.getpid()}-{next(_TMP)}")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def write_bundle(path, manifest, members):
    """Write a bundle; returns the sha256 of the file written. `manifest` gets
    "format" and "files" (member -> sha256) filled in."""
    manifest = dict(manifest)
    manifest["format"] = FORMAT
    manifest["files"] = {n: sha256_bytes(members[n]) for n in sorted(members)}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), MIMETYPE, compress_type=zipfile.ZIP_STORED)
        z.writestr("manifest.json", json.dumps(manifest, indent=1, sort_keys=True) + "\n",
                   compress_type=zipfile.ZIP_DEFLATED)
        for n in sorted(members):
            z.writestr(n, members[n], compress_type=zipfile.ZIP_DEFLATED)
    data = buf.getvalue()
    write_atomic(path, data)
    return sha256_bytes(data)


class Bundle:
    def __init__(self, path, manifest, data):
        self.path, self.manifest, self._data = os.fspath(path), manifest, data

    def names(self):
        with zipfile.ZipFile(io.BytesIO(self._data)) as z:
            return [n for n in z.namelist() if n not in ("mimetype", "manifest.json")]

    def read(self, name):
        with zipfile.ZipFile(io.BytesIO(self._data)) as z:
            try:
                return z.read(name)
            except KeyError as e:
                raise FormatError(f"{os.path.basename(self.path)}: member {name} not found") from None
            except (zlib.error, NotImplementedError, RuntimeError, zipfile.BadZipFile) as e:
                raise FormatError(f"{os.path.basename(self.path)}: cannot read {name} ({type(e).__name__})") from None

    def check(self):
        """Warnings: members whose checksum differs from the manifest, and
        members the manifest lists but the zip lacks."""
        out, names = [], set(self.names())
        for n, sha in sorted(self.manifest.get("files", {}).items()):
            if n not in names:
                out.append(f"{os.path.basename(self.path)}: {n} is listed but missing")
            else:
                try:
                    data = self.read(n)
                    if sha256_bytes(data) != sha:
                        out.append(f"{os.path.basename(self.path)}: {n} does not match its checksum")
                except FormatError as e:
                    # If read() raises FormatError, extract the reason (the exception class and details)
                    error_str = str(e)
                    # Extract the part in parentheses if present, otherwise use the whole message
                    if "(" in error_str and ")" in error_str:
                        reason = error_str[error_str.rfind("("):error_str.rfind(")")+1]
                    else:
                        reason = error_str.split(": ")[-1]
                    out.append(f"{os.path.basename(self.path)}: {n} cannot be read {reason}")
        return out


def read_bundle(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if z.read("mimetype") != MIMETYPE.encode():
                raise FormatError(f"{path}: wrong mimetype, not an .arjita bundle")
            manifest = json.loads(z.read("manifest.json"))
    except FormatError:
        raise
    except OSError:
        # Allow OSError to propagate for missing/unreadable files
        raise
    except (zipfile.BadZipFile, KeyError, ValueError, zlib.error, NotImplementedError, RuntimeError) as e:
        raise FormatError(f"{path}: not an .arjita bundle ({e})") from None

    # Validate that manifest is a dict
    if not isinstance(manifest, dict):
        raise FormatError(f"{path}: manifest is not an object")
    if not isinstance(manifest.get("cell"), str):
        raise FormatError(f"{path}: manifest has no cell name")

    # Validate and extract format (must be int, not bool which is a subclass of int)
    format_val = manifest.get("format", 0)
    if isinstance(format_val, bool) or not isinstance(format_val, int):
        raise FormatError(f"{path}: manifest format must be an integer")
    major = format_val

    if major > FORMAT:
        raise FormatError(f"{path}: format {major} is newer than this reader ({FORMAT})")
    return Bundle(path, manifest, data)


def write_ref(path, cell, target_rel):
    write_atomic(path, (json.dumps({"format": FORMAT, "cell": cell, "path": target_rel},
                                   indent=1, sort_keys=True) + "\n").encode())


def read_ref(path):
    try:
        with open(path, encoding="utf-8") as f:
            ref = json.load(f)
    except (json.JSONDecodeError, ValueError) as e:
        raise FormatError(f"{path}: malformed JSON ({e})") from None

    # Validate that ref is a dict
    if not isinstance(ref, dict):
        raise FormatError(f"{path}: reference is not an object")

    # Validate required keys exist and are strings
    if "cell" not in ref:
        raise FormatError(f"{path}: reference missing required 'cell' key")
    if not isinstance(ref.get("cell"), str):
        raise FormatError(f"{path}: reference 'cell' must be a string")

    if "path" not in ref:
        raise FormatError(f"{path}: reference missing required 'path' key")
    if not isinstance(ref.get("path"), str):
        raise FormatError(f"{path}: reference 'path' must be a string")

    # Validate format is an integer (must be int, not bool which is a subclass of int)
    format_val = ref.get("format", 0)
    if isinstance(format_val, bool) or not isinstance(format_val, int):
        raise FormatError(f"{path}: reference format must be an integer")
    major = format_val

    if major > FORMAT:
        raise FormatError(f"{path}: format {major} is newer than this reader ({FORMAT})")
    return ref
