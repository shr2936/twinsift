"""Rules about what Twinsift may touch, plus the few low-level file primitives.

Every path that is scanned, moved or restored goes through this module.
"""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

QUARANTINE_NAME = "_Twinsift_Quarantine"

_HIDDEN = 0x2
_SYSTEM = 0x4
_REPARSE_POINT = 0x400  # symlinks, junctions, mount points
_OFFLINE = 0x1000
_RECALL_ON_OPEN = 0x40000  # cloud placeholder
_RECALL_ON_DATA_ACCESS = 0x400000  # cloud placeholder
_SKIP_ATTRIBUTES = (_HIDDEN | _SYSTEM | _REPARSE_POINT | _OFFLINE
                    | _RECALL_ON_OPEN | _RECALL_ON_DATA_ACCESS)

# Folders that belong to the OS or to programs, never to the user's documents.
SKIP_DIR_NAMES = {
    "windows", "program files", "program files (x86)", "programdata", "appdata",
    "$recycle.bin", "system volume information", "node_modules", "__pycache__",
    "site-packages", QUARANTINE_NAME.lower(),
}


class UnsafePath(ValueError):
    """Raised when a path is one Twinsift refuses to work on."""


def _norm(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.abspath(path))


def is_within(path: str | os.PathLike, parent: str | os.PathLike) -> bool:
    """True if `path` is `parent` or inside it, comparing as written (no link resolution)."""
    child, base = _norm(path), _norm(parent)
    return child == base or child.startswith(base.rstrip("\\/") + os.sep)


def resolves_within(path: str | os.PathLike, parent: str | os.PathLike) -> bool:
    """Like `is_within`, after following links and junctions on both sides."""
    return is_within(os.path.realpath(path), os.path.realpath(parent))


def _protected_dirs() -> list[str]:
    names = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData",
             "APPDATA", "LOCALAPPDATA")
    found = [os.environ[n] for n in names if os.environ.get(n)]
    profile = os.environ.get("USERPROFILE")
    if profile:
        found.append(os.path.join(profile, "AppData"))
    return found


def check_root(path: str | os.PathLike) -> str:
    """Validate a folder the user chose; return its real absolute path."""
    text = str(path).strip().strip('"')
    if not text:
        raise UnsafePath("No folder given.")
    if not os.path.isabs(text):
        raise UnsafePath(f"Give a full path, not a relative one: {text}")
    real = os.path.realpath(text)
    if not os.path.isdir(real):
        raise UnsafePath(f"Not a folder: {text}")
    if os.path.dirname(real) == real or os.path.splitdrive(real)[1] in ("", "\\", "/"):
        raise UnsafePath(f"Refusing to scan a whole drive or share: {real}")
    for protected in _protected_dirs():
        if is_within(real, protected):
            raise UnsafePath(f"Refusing to scan a Windows or program folder: {real}")
    profile = os.environ.get("USERPROFILE")
    if profile and (_norm(real) == _norm(profile) or _norm(real) == _norm(os.path.dirname(profile))):
        raise UnsafePath("Refusing to scan a whole user profile. Choose a folder inside it.")
    if any(part.lower() == QUARANTINE_NAME.lower() for part in Path(real).parts):
        raise UnsafePath("That folder is a Twinsift quarantine.")
    return real


def skip_reason(name: str, info: os.stat_result, is_dir: bool) -> str | None:
    """Why a directory entry must be left alone, or None if it is fair game."""
    attributes = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attributes & _REPARSE_POINT:
        return "link or junction"
    if attributes & (_OFFLINE | _RECALL_ON_OPEN | _RECALL_ON_DATA_ACCESS):
        return "cloud-only placeholder"
    if attributes & _SKIP_ATTRIBUTES or name.startswith("."):
        return "hidden or system"
    if is_dir and name.lower() in SKIP_DIR_NAMES:
        return "system or program folder"
    return None


def sha256_file(path: str | os.PathLike) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def move_no_overwrite(source: str, destination: str) -> None:
    """Rename within one volume, failing (never replacing) if the destination exists.

    A rename cannot lose data: there is no copy-then-delete step anywhere in Twinsift.
    """
    if os.name == "nt":
        os.rename(source, destination)  # Windows refuses to overwrite
    else:  # POSIX rename would silently replace; link() does not
        os.link(source, destination)
        os.unlink(source)
