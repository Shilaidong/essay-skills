"""Safe project input copying and deterministic workspace snapshots.

Only the Python 3.11 standard library is used.  All filesystem traversal is
performed without following symlinks, junctions, or other reparse points.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import shutil
from pathlib import Path


MAX_FILES = 100_000
MAX_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB
_CHUNK = 1024 * 1024

# Version-control metadata and dependency/build caches.  "dist" is deliberately
# not in this list: it is a retained deliverable for snapshots and copies.
_IGNORE_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".bzr",
        "node_modules",
        "bower_components",
        "jspm_packages",
        ".venv",
        "venv",
        ".virtualenv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".pyright",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".cache",
        ".parcel-cache",
        ".turbo",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".angular",
        ".npm",
        ".pnpm-store",
        ".yarn",
        ".gradle",
        ".local-team-cache",
    }
)

# Credential-bearing directories that must never be copied as inputs.
_SENSITIVE_DIRS = frozenset(
    {
        ".codex",
        ".agents",
        ".dsh",
        ".ssh",
        ".zcode",
        ".gnupg",
        ".aws",
        ".azure",
        ".kube",
        ".docker",
        ".secrets",
        ".sops",
        ".password-store",
        ".terraform",
        "secrets",
        "credentials",
    }
)

_SECRET_EXACT = frozenset(
    {
        ".env",
        ".gitconfig",
        "provider_config.json",
        "auth.json",
        "tokens.json",
        "cookies",
        "login data",
        "local state",
        ".npmrc",
        ".yarnrc",
        ".yarnrc.yml",
        ".pypirc",
        ".netrc",
        "_netrc",
        ".git-credentials",
        ".htpasswd",
        ".pgpass",
        ".my.cnf",
        ".dockercfg",
        ".boto",
        ".s3cfg",
        "credentials",
        "credential",
        "credentials.json",
        "credential.json",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
        "secrets.toml",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "id_ecdsa_sk",
        "id_ed25519_sk",
    }
)
_SECRET_SUFFIXES = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
    ".env",
    ".secret",
    ".secrets",
)
_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}
)
_HAS_WINDOWS = os.name == "nt"
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _fold(name: str) -> str:
    return name.casefold() if _HAS_WINDOWS else name


def _is_reparse(st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    tag = getattr(st, "st_reparse_tag", 0)
    return bool(attrs & _REPARSE) or bool(tag)


def _is_link_like(st: os.stat_result) -> bool:
    return _is_reparse(st)


def _has_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _bad_component(part: str) -> bool:
    if part in ("", ".", ".."):
        return True
    if "/" in part or "\\" in part or ":" in part or "\x00" in part:
        return True
    if _has_surrogate(part):
        return True
    # Windows silently strips trailing spaces/dots from path components.
    if part.rstrip(" .") != part:
        return True
    stem = part.split(".", 1)[0].rstrip(" ").casefold()
    if stem in _WINDOWS_RESERVED:
        return True
    if len(part) > 255:
        return True
    return False


def _is_ignored_dir(name: str) -> bool:
    return _fold(name) in _IGNORE_DIRS


def _is_sensitive_dir(name: str) -> bool:
    return _fold(name) in _SENSITIVE_DIRS


def _is_secret_file(name: str) -> bool:
    low = _fold(name)
    if low in _SECRET_EXACT:
        return True
    if low.startswith(".env"):
        return True
    if low.endswith(_SECRET_SUFFIXES):
        return True
    # Common generated credential filenames.
    if re.search(
        r"(?:^|[._-])(?:credential|credentials|secret|secrets|service[-_]?account|"
        r"private[-_]?key|api[-_]?key|access[-_]?token)(?:[._-].*)?$",
        low,
    ):
        return True
    return False


def safe(part):
    return (
        not _bad_component(part)
        and not _is_sensitive_dir(part)
        and not _is_ignored_dir(part)
        and not _is_secret_file(part)
        and not Path(part).is_reserved()
    )


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def regular(path):
    info = path.lstat()
    return not _is_link_like(info) and (
        stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    )


def copy_inputs(req, workspace, *, skill=False):
    stats = {"files": 0, "bytes": 0, "skipped": 0}
    if "source" not in req and "include" not in req:
        return stats
    items = req.get("include")
    require(
        isinstance(items, list) and items and isinstance(req.get("source"), str),
        "Provide source and include together",
    )
    base = Path(req["source"])
    require(
        base.is_absolute() and not str(base).startswith("\\\\") and base.is_dir() and regular(base),
        "Use a local absolute project directory",
    )
    base = base.resolve(strict=True)
    dest = workspace.resolve(strict=True)
    home = Path.home().resolve()
    require(
        base != home and not home.is_relative_to(base) and base.parent != base, "Select a project directory"
    )
    if not skill:
        require(
            not any(_is_sensitive_dir(part) or _is_ignored_dir(part) for part in base.parts),
            "Private source path",
        )
        require(
            not any(
                base.is_relative_to(home / p)
                for p in (
                    "AppData/Local/Google/Chrome/User Data",
                    "AppData/Local/Microsoft/Edge/User Data",
                    "AppData/Roaming/Mozilla/Firefox",
                )
            ),
            "Private source path",
        )
    require(not dest.is_relative_to(base) and not base.is_relative_to(dest), "Overlapping projects")
    visited = set()

    def add(p):
        if p in visited:
            return
        visited.add(p)
        if p != base and (not safe(p.name) or not regular(p)):
            stats["skipped"] += 1
            return
        require(p.resolve(strict=True).is_relative_to(base), "Input escaped root")
        target = dest / p.relative_to(base)
        require(target.resolve().is_relative_to(dest), "Destination escaped root")
        if p.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            for child in p.iterdir():
                add(child)
            return
        stats["files"] += 1
        stats["bytes"] += p.stat().st_size
        require(
            stats["files"] <= MAX_FILES and stats["bytes"] <= MAX_BYTES,
            "Project exceeds 100000 files or 4 GiB",
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        with p.open("rb") as source, target.open("xb") as output:
            info = os.fstat(source.fileno())
            require(
                info.st_nlink == 1 and stat.S_ISREG(info.st_mode) and not _is_link_like(info),
                "Unsafe input file",
            )
            shutil.copyfileobj(source, output, _CHUNK)
            require(
                output.tell() == info.st_size and p.stat().st_size == info.st_size,
                "Input changed during copy",
            )

    for item in items:
        require(isinstance(item, str) and item.strip() and ":" not in item, "Invalid relative path")
        rel = Path(item)
        require(not rel.anchor and (rel.parts or item == "."), "Select a relative path")
        p = base
        for part in rel.parts:
            require(safe(part), "Unsafe input path")
            p = p / part
            require(regular(p), "Links and special files are not allowed")
        add(p)
    return stats


def snapshot(workspace: Path) -> dict[str, str]:
    """Return ``{posix relative path: sha256}`` for ordinary files.

    VCS metadata and dependency caches are ignored; ``dist`` is retained.
    Any symlink, junction/reparse point, hardlink, or special file encountered
    is rejected with ``ValueError`` instead of being followed or hashed.
    """
    ws_arg = Path(workspace)
    try:
        root_st = os.lstat(ws_arg)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"workspace does not exist: {ws_arg}") from exc
    if _is_link_like(root_st):
        raise ValueError("workspace must not be a link")
    if not stat.S_ISDIR(root_st.st_mode):
        raise ValueError("workspace must be a directory")
    root = Path(os.path.realpath(ws_arg))

    result: dict[str, str] = {}

    def walk(rel: tuple[str, ...], directory: Path) -> None:
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: _fold(e.name))
        except OSError as exc:
            raise OSError(f"cannot read directory: {'/'.join(rel) or '.'}") from exc
        for entry in entries:
            name = entry.name
            rel_child = rel + (name,)
            rel_posix = "/".join(rel_child)
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise OSError(f"cannot stat: {rel_posix}") from exc
            if _is_link_like(st):
                raise ValueError(f"link is not allowed in workspace: {rel_posix}")
            if _is_ignored_dir(name):
                continue
            if stat.S_ISDIR(st.st_mode):
                walk(rel_child, directory / name)
                continue
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"non-regular file in workspace: {rel_posix}")
            if st.st_nlink > 1:
                raise ValueError(f"hardlink is not allowed in workspace: {rel_posix}")
            h = hashlib.sha256()
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
            nofollow = getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(directory / name, flags | nofollow)
            try:
                fst = os.fstat(fd)
                if not stat.S_ISREG(fst.st_mode) or _is_link_like(fst) or fst.st_nlink > 1:
                    raise ValueError(f"non-regular file in workspace: {rel_posix}")
                with os.fdopen(fd, "rb") as f:
                    fd = -1
                    while True:
                        chunk = f.read(_CHUNK)
                        if not chunk:
                            break
                        h.update(chunk)
            finally:
                if fd >= 0:
                    os.close(fd)
            result[rel_posix] = h.hexdigest()

    walk((), root)
    return result


__all__ = ["copy_inputs", "snapshot"]
