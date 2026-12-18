#!/usr/bin/env python3
"""The Compose files a deployment was made with, kept on its containers for a rollback (scripts/deploy.sh).

    compose_record.py pack <base> <file>...   the record on stdout: the value of the yggdrasil.compose label
    compose_record.py unpack <dir>            the record on stdin; writes its files into <dir> and prints the
                                              base, then each file's path, one per line, in the -f order

A rollback must run the previous image with the Compose files that deployed it, not with the failed version's:
an application's own docker-compose.yml, and yggdrasil's stacks/*.yml, change between versions (a variable the
old image needs and the new file no longer passes). The workspace is gone by then and the old commit may not be
fetched, so deploy.sh records the files on the containers they started.

The record holds the files as written, `${NAME}` placeholders and all: never a resolved value, never the env
file. Anyone who can inspect the container can read it, as they can read its resolved environment already.
`base` says which directory Compose resolved the files' relative paths against (the first file's): `app`, the
application checkout, or `stacks`, yggdrasil's stacks/. A rollback resolves them against this run's copy of the
same directory (--project-directory), the old one being wiped with the workspace.

Format: base64 of gzip (mtime 0) of {"v": 1, "base": ..., "files": [{"name": ..., "text": ...}, ...]}. pack
exits 3 when the record would exceed LIMIT (64 KiB): the deploy goes on without one, and a rollback to it uses the
Compose files of the deploy that rolls back, as before records existed. unpack exits 1 on anything it does not
recognise, writing nothing outside <dir> and nothing but the names it makes itself.
"""

import base64
import binascii
import gzip
import json
import os
import pathlib
import re
import sys
import zlib

LIMIT = 64 * 1024
BASES = ("app", "stacks")
MAX_FILES = 16
VERSION = 1


def pack(base, paths):
    """-> the record of `paths` (Compose files, in -f order) resolved against `base`."""
    if base not in BASES:
        raise ValueError(f"base must be one of {', '.join(BASES)}, not {base!r}")
    if not paths or len(paths) > MAX_FILES:
        raise ValueError(f"between 1 and {MAX_FILES} files, not {len(paths)}")
    files = [{"name": pathlib.Path(path).name, "text": pathlib.Path(path).read_text(encoding="utf-8")}
             for path in paths]
    document = json.dumps({"v": VERSION, "base": base, "files": files}, separators=(",", ":"), sort_keys=True)
    return base64.b64encode(gzip.compress(document.encode("utf-8"), mtime=0)).decode("ascii")


def unpack(record, directory):
    """Writes the record's files into `directory` as <n>-<name>. -> (base, [paths])."""
    try:
        document = json.loads(gzip.decompress(base64.b64decode(record.strip(), validate=True)).decode("utf-8"))
    except (binascii.Error, OSError, EOFError, zlib.error, UnicodeDecodeError, ValueError) as problem:
        raise ValueError(f"not a Compose record: {problem}") from None
    if not isinstance(document, dict) or document.get("v") != VERSION:
        raise ValueError("not a Compose record of version 1")
    base, files = document.get("base"), document.get("files")
    if base not in BASES:
        raise ValueError(f"unknown base {base!r}")
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise ValueError("no files, or too many")
    paths = []
    directory = pathlib.Path(directory)
    for number, entry in enumerate(files, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not isinstance(entry.get("text"), str):
            raise ValueError(f"file {number} is not a name and a text")
        # Only a name made here: whatever the record says, nothing is written outside the directory.
        name = re.sub(r"[^A-Za-z0-9._-]", "_", entry["name"]).lstrip(".")[:100] or "compose.yml"
        path = directory / f"{number}-{name}"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(entry["text"])
        paths.append(str(path))
    return base, paths


def main(arguments):
    if len(arguments) >= 3 and arguments[0] == "pack":
        try:
            record = pack(arguments[1], arguments[2:])
        except (OSError, UnicodeDecodeError, ValueError) as problem:
            print(f"compose_record: {problem}", file=sys.stderr)
            return 1
        if len(record) > LIMIT:
            print(f"compose_record: the record is {len(record)} bytes, over the {LIMIT} the label may hold",
                  file=sys.stderr)
            return 3
        print(record)
        return 0
    if len(arguments) == 2 and arguments[0] == "unpack":
        try:
            base, paths = unpack(sys.stdin.read(), arguments[1])
        except (OSError, ValueError) as problem:
            print(f"compose_record: {problem}", file=sys.stderr)
            return 1
        print(base)
        for path in paths:
            print(path)
        return 0
    print("usage: compose_record.py pack <app|stacks> <file>... | unpack <dir> (the record on stdin)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
