"""Shared platform paths for the Python components.

The Lua script mirrors this small contract independently because mpv may have
started before the panel. Keep the precedence here deliberately simple.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

APP_NAME = "wiz-ambilight"


class PathResolutionError(RuntimeError):
    """Raised when a platform directory cannot be resolved or created."""


def is_windows() -> bool:
    return os.name == "nt"


def _env(name: str) -> Optional[str]:
    value = os.environ.get(name)
    return value if value else None


def _windows_home() -> Path:
    userprofile = _env("USERPROFILE")
    if userprofile:
        return Path(userprofile)
    drive = _env("HOMEDRIVE")
    homepath = _env("HOMEPATH")
    if drive and homepath:
        return Path(drive + homepath)
    raise PathResolutionError(
        "cannot resolve the Windows home directory: set USERPROFILE "
        "or both HOMEDRIVE and HOMEPATH"
    )


def config_dir() -> Path:
    """Return the application configuration directory without creating it."""
    override = _env("XDG_CONFIG_HOME")
    if override:
        base = Path(override)
    elif is_windows():
        appdata = _env("APPDATA")
        base = Path(appdata) if appdata else _windows_home() / "AppData" / "Roaming"
    else:
        base = Path.home() / ".config"
    return base / APP_NAME


def runtime_dir() -> Path:
    """Return and create the shared runtime directory."""
    override = _env("XDG_RUNTIME_DIR")
    if override:
        base = Path(override)
    elif is_windows():
        base = Path(
            _env("LOCALAPPDATA")
            or (_windows_home() / "AppData" / "Local")
        )
    else:
        base = Path("/tmp")
    path = base / APP_NAME
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as error:
        raise PathResolutionError(
            f"could not create runtime directory {path}: {error}"
        ) from error
    return path
