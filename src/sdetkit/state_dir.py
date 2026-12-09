"""Where SDETKit keeps what it writes about a project: outside the project (finding #8).

Commands that judge a repository used to leave `.sdetkit/` (the latest gate run, doctor's run
history, trends, review evidence) and `build/code-scanning.sarif` inside it, so a clean checkout
read as changed and a person had to ignore or delete files they never asked for. They now go to
one folder per project in the user's cache:

- `$SDETKIT_CACHE_DIR`, when set (CI can point it at a folder it keeps);
- otherwise `%LOCALAPPDATA%\\sdetkit\\Cache` on Windows, `~/Library/Caches/sdetkit` on macOS and
  `$XDG_CACHE_HOME/sdetkit` (default `~/.cache/sdetkit`) elsewhere.

Inside it, `projects/<folder name>-<12 hex digits>` is the project's: the digits come from the
project's resolved path, so two checkouts with the same name keep apart and the same checkout
finds its history again. A report a person asks for still goes where `--out` says.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

CACHE_DIR_ENV = "SDETKIT_CACHE_DIR"
# How the folder reads in a command or a stable report: the same on every machine.
SHOWN_PREFIX = "<sdetkit-cache>"


def cache_home() -> Path:
    """The user's SDETKit cache folder (see the module docstring)."""

    override = os.environ.get(CACHE_DIR_ENV, "").strip()
    if override:
        # Absolute: a relative folder would depend on where each command runs, and doctor
        # rejects a workspace path that climbs out with `..`.
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        return (Path(local) if local else Path.home() / "AppData" / "Local") / "sdetkit" / "Cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "sdetkit"
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    return (Path(xdg) if xdg else Path.home() / ".cache") / "sdetkit"


def project_state_dir(root: Path) -> Path:
    """The folder that holds what SDETKit writes about the project at `root`."""

    resolved = Path(root).resolve()
    key = os.path.normcase(str(resolved))
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", resolved.name).strip(".-") or "project"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return cache_home() / "projects" / f"{name}-{digest}"


def shown(path: Path | str, root: Path) -> str:
    """`path` as a command or a stable report shows it: under the project's state folder it
    reads `<sdetkit-cache>/...`, so no machine's cache path (or user name) is printed."""

    text = str(path).replace("\\", "/")
    state = project_state_dir(root).as_posix()
    if text == state:
        return SHOWN_PREFIX
    if text.startswith(state + "/"):
        return SHOWN_PREFIX + text[len(state) :]
    return text
