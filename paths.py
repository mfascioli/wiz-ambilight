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


def config_home() -> Path:
    """Return the platform base for user configuration without the app name."""
    override = _env("XDG_CONFIG_HOME")
    if override:
        return Path(override)
    if is_windows():
        appdata = _env("APPDATA")
        return Path(appdata) if appdata else _windows_home() / "AppData" / "Roaming"
    return Path.home() / ".config"


def config_dir() -> Path:
    """Return the application configuration directory without creating it."""
    return config_home() / APP_NAME


def mpv_scripts_dir() -> Path:
    """Return mpv's per-user scripts directory without creating it."""
    return config_home() / "mpv" / "scripts"


def _ensure_app_directory(path: Path) -> Path:
    """Create/secure an application-owned directory (the leaf only).

    Windows goes through ``platform_acl`` (real DACLs, imported lazily);
    POSIX keeps the historical ``0700`` mkdir. Tests that simulate
    Windows path resolution patch this seam, because they assert the
    resolved path, not the ACL.
    """
    if os.name == "nt":
        import platform_acl

        return platform_acl.ensure_app_directory(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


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
        return _ensure_app_directory(path)
    except OSError as error:
        raise PathResolutionError(
            f"could not create runtime directory {path}: {error}"
        ) from error
