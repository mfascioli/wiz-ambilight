"""Windows private-file protection through real DACLs.

POSIX builds express "private" with mode bits (``0700`` directories,
``0600`` files). Windows has no equivalent: ``os.chmod`` can only toggle
the read-only attribute and file-creation modes are ignored, so a
``0600`` request silently does nothing there. This module is the Windows
counterpart. It is imported lazily by the application and only ever
called on Windows; nothing here runs on Linux or macOS.

The contract, expressed with exact SIDs (never account names, which are
localised and ambiguous):

- Principals: the current user's SID (from the process token),
  ``NT AUTHORITY\\SYSTEM`` and ``BUILTIN\\Administrators``, each with
  FullControl. Administrators therefore retain access; this protects
  against other ordinary accounts, not against local administrators.
- The DACL is protected (``SE_DACL_PROTECTED``) so no broader ACE can be
  inherited back from a parent such as ``%LOCALAPPDATA%``.
- Directory ACEs carry object+container inheritance; file ACEs do not
  inherit anything.
- The owner and SACL are never changed, and no privilege is requested,
  so securing a file never needs elevation. One ownership nuance: some
  environments (GitHub's windows-latest runners, for example) stamp new
  objects with the Administrators group as owner instead of the user
  SID. That is accepted as the current user's own ownership only when
  the user actually is an administrator; a foreign account's files are
  still refused.

Failures are raised as :class:`PlatformAclError` (an ``OSError`` carrying
the Windows error code) or ``PermissionError``. A failed ACL operation
never falls back to inherited permissions: callers either get a verified
private object or an exception.
"""

from __future__ import annotations

import ctypes
import functools
import os
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from typing import Iterator, NamedTuple, Optional

# --------------------------------------------------------------------------- #
# Win32 constants
# --------------------------------------------------------------------------- #

SE_FILE_OBJECT = 1
OWNER_SECURITY_INFORMATION = 0x00000001
GROUP_SECURITY_INFORMATION = 0x00000002
DACL_SECURITY_INFORMATION = 0x00000004
PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000

SE_DACL_PRESENT = 0x0004
SE_DACL_PROTECTED = 0x1000

SDDL_REVISION_1 = 1

TOKEN_QUERY = 0x0008
TokenUser = 1
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_ALREADY_EXISTS = 183

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
GENERIC_ALL = 0x10000000

FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004

CREATE_NEW = 1
CREATE_ALWAYS = 2

FILE_ATTRIBUTE_NORMAL = 0x80
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

DRIVE_REMOTE = 4

# ACE types (winnt.h)
ACCESS_ALLOWED_ACE_TYPE = 0x00
ACCESS_DENIED_ACE_TYPE = 0x01
SYSTEM_AUDIT_ACE_TYPE = 0x02
ACCESS_ALLOWED_OBJECT_ACE_TYPE = 0x05
ACCESS_DENIED_OBJECT_ACE_TYPE = 0x06

# ACE flags
OBJECT_INHERIT_ACE = 0x01
CONTAINER_INHERIT_ACE = 0x02
INHERIT_ONLY_ACE = 0x08
INHERITED_ACE = 0x10

# Specific rights, used to check that the user can actually do its job.
FILE_GENERIC_READ = 0x00120089
FILE_GENERIC_WRITE = 0x00120116
FILE_GENERIC_ALL = 0x001F01FF

SYSTEM_SID = "S-1-5-18"  # NT AUTHORITY\SYSTEM
ADMINISTRATORS_SID = "S-1-5-32-544"  # BUILTIN\Administrators
EVERYONE_SID = "S-1-1-0"
AUTHENTICATED_USERS_SID = "S-1-5-11"
BUILTIN_USERS_SID = "S-1-5-32-545"
INTERACTIVE_SID = "S-1-5-4"
ANONYMOUS_SID = "S-1-5-7"
OWNER_RIGHTS_SID = "S-1-3-4"

BROAD_SIDS = frozenset(
    {
        EVERYONE_SID,
        AUTHENTICATED_USERS_SID,
        BUILTIN_USERS_SID,
        INTERACTIVE_SID,
        ANONYMOUS_SID,
        OWNER_RIGHTS_SID,
    }
)

# Files the application creates in its own directories (non-recursive).
CONFIG_FILE_NAMES = ("lights.json", "scenes.json")
RUNTIME_FILE_PATTERNS = (
    "mix.json",
    "gui-daemon.json",
    "control.json",
    "lux.json",
    "state*.json",
    "stats-*.json",
    "*.tmp",
    "*.bak",
)


class PlatformAclError(OSError):
    """A Windows ACL operation failed or a path is not safe to secure."""


class AceInfo(NamedTuple):
    sid: Optional[str]
    access_mask: int
    ace_type: int
    ace_flags: int

    @property
    def kind(self) -> str:
        if self.ace_type in (ACCESS_ALLOWED_ACE_TYPE, ACCESS_ALLOWED_OBJECT_ACE_TYPE):
            return "allow"
        if self.ace_type in (ACCESS_DENIED_ACE_TYPE, ACCESS_DENIED_OBJECT_ACE_TYPE):
            return "deny"
        return "other"


class DaclInfo(NamedTuple):
    path: str
    is_directory: bool
    protected: bool
    dacl_present: bool
    owner_sid: Optional[str]
    entries: tuple


# --------------------------------------------------------------------------- #
# ctypes plumbing (loaded lazily, Windows only)
# --------------------------------------------------------------------------- #


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class _TokenUser(ctypes.Structure):
    _fields_ = [("User", _SidAndAttributes)]


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _AceHeader(ctypes.Structure):
    _fields_ = [
        ("AceType", wintypes.BYTE),
        ("AceFlags", wintypes.BYTE),
        ("AceSize", wintypes.WORD),
    ]


class _AclSizeInformation(ctypes.Structure):
    _fields_ = [("AceCount", wintypes.WORD), ("AclBytes", wintypes.DWORD)]


_APIS = None


def _require_windows() -> None:
    if os.name != "nt":
        raise PlatformAclError("platform_acl is Windows-only")


def _load_apis():
    global _APIS
    if _APIS is not None:
        return _APIS
    _require_windows()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.CreateDirectoryW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(_SecurityAttributes),
    ]
    kernel32.CreateDirectoryW.restype = wintypes.BOOL
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_SecurityAttributes),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetDriveTypeW.restype = wintypes.UINT

    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = (
        wintypes.BOOL
    )
    advapi32.GetSecurityDescriptorControl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetSecurityDescriptorControl.restype = wintypes.BOOL
    advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi32.SetFileSecurityW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    advapi32.SetFileSecurityW.restype = wintypes.BOOL
    advapi32.GetAclInformation.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_int,
    ]
    advapi32.GetAclInformation.restype = wintypes.BOOL
    advapi32.GetAce.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetAce.restype = wintypes.BOOL

    _APIS = (kernel32, advapi32)
    return _APIS


def _win_error(context: str, code: Optional[int] = None) -> PlatformAclError:
    if code is None:
        code = ctypes.get_last_error()
    error = PlatformAclError(code, f"{context}: {ctypes.FormatError(code)}")
    try:
        error.winerror = code
    except (AttributeError, TypeError):
        pass
    return error


def _check(ok: bool, context: str) -> None:
    if not ok:
        raise _win_error(context)


def _sid_to_string(sid_ptr) -> str:
    _, advapi32 = _load_apis()
    text = ctypes.c_wchar_p()
    _check(
        bool(advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(text))),
        "ConvertSidToStringSidW",
    )
    try:
        if not text.value:
            raise PlatformAclError("ConvertSidToStringSidW returned an empty SID")
        return text.value
    finally:
        kernel32, _ = _load_apis()
        kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))


@contextmanager
def _security_descriptor(sddl: str) -> Iterator[int]:
    _, advapi32 = _load_apis()
    descriptor = ctypes.c_void_p()
    size = wintypes.DWORD()
    _check(
        bool(
            advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, SDDL_REVISION_1, ctypes.byref(descriptor), ctypes.byref(size)
            )
        ),
        "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    )
    try:
        yield descriptor.value
    finally:
        kernel32, _ = _load_apis()
        kernel32.LocalFree(descriptor)


def current_user_sid() -> str:
    """Return the current user's SID string, taken from the process token.

    The token SID does not change for the life of the process (UAC
    elevation changes the token's privileges, not its user), so it is
    read once and cached.
    """
    return _current_user_sid_cached()


@functools.lru_cache(maxsize=1)
def _current_user_sid_cached() -> str:
    kernel32, advapi32 = _load_apis()
    token = wintypes.HANDLE()
    _check(
        bool(
            advapi32.OpenProcessToken(
                kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)
            )
        ),
        "OpenProcessToken",
    )
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(
            token, TokenUser, None, 0, ctypes.byref(size)
        )
        if ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER or size.value == 0:
            raise _win_error("GetTokenInformation(TokenUser)")
        buffer = ctypes.create_string_buffer(size.value)
        _check(
            bool(
                advapi32.GetTokenInformation(
                    token, TokenUser, buffer, size, ctypes.byref(size)
                )
            ),
            "GetTokenInformation(TokenUser)",
        )
        sid_ptr = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents.User.Sid
        if not sid_ptr:
            raise PlatformAclError("the process token has no user SID")
        return _sid_to_string(sid_ptr)
    finally:
        kernel32.CloseHandle(token)


@functools.lru_cache(maxsize=1)
def _user_is_administrator() -> bool:
    """True when the current account belongs to Administrators.

    The token's group list is scanned directly rather than using
    CheckTokenMembership: on a UAC-filtered token (the common case for
    CI runners and elevated shells) Administrators is present but
    deny-only, so membership-by-enabled-group reports False even
    though the account is an administrator — which is the fact the
    ownership check needs.
    """
    kernel32, advapi32 = _load_apis()
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)
    ):
        return False
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, 2, None, 0, ctypes.byref(size))  # TokenGroups
        if ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER or size.value == 0:
            return False
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(
            token, 2, buffer, size, ctypes.byref(size)
        ):
            return False
        count = int.from_bytes(buffer.raw[0:4], "little")
        if count == 0 or count > 4096:
            return False
        pointer_size = ctypes.sizeof(ctypes.c_void_p)
        header_size = 8 if pointer_size == 8 else 4
        entry_size = 16 if pointer_size == 8 else 8
        raw = buffer.raw
        for index in range(count):
            offset = header_size + index * entry_size
            if offset + pointer_size > len(raw):
                return False
            sid_ptr = int.from_bytes(raw[offset : offset + pointer_size], "little")
            if sid_ptr and _sid_to_string(sid_ptr) == ADMINISTRATORS_SID:
                return True
        return False
    except (OSError, ctypes.ArgumentError):
        return False
    finally:
        kernel32.CloseHandle(token)


def is_current_user_owner(owner_sid) -> bool:
    """True when *owner_sid* is the current user's own ownership.

    That is normally the user SID from the token. Some environments
    (notably CI runners whose account is a local administrator) stamp
    new objects with the Administrators group as owner instead; that
    counts as the user's own ownership only when the user actually is
    an administrator, never for a foreign account.
    """
    if owner_sid is None:
        return False
    if owner_sid == current_user_sid():
        return True
    return owner_sid == ADMINISTRATORS_SID and _user_is_administrator()


def _directory_sddl(user_sid: str) -> str:
    return (
        f"D:P(A;OICI;FA;;;{user_sid})"
        f"(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
    )


def _file_sddl(user_sid: str) -> str:
    return f"D:P(A;;FA;;;{user_sid})(A;;FA;;;SY)(A;;FA;;;BA)"


# --------------------------------------------------------------------------- #
# Path safety
# --------------------------------------------------------------------------- #


def _is_reparse_point(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    if attributes & FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    try:
        return path.is_symlink()
    except OSError:
        return False


def _check_no_reparse(path: Path) -> None:
    """Refuse if any existing component of *path* is a reparse point."""
    anchor = Path(path.anchor) if path.anchor else Path(".")
    current = anchor
    for part in path.parts[1:]:
        current = current / part
        if _is_reparse_point(current):
            raise PlatformAclError(
                f"refusing to follow the reparse point at {current}; "
                f"secure the real directory instead"
            )


def _check_local_filesystem(path: Path) -> None:
    text = str(path)
    if text.startswith("\\\\") or text.startswith("//"):
        raise PlatformAclError(
            f"refusing to set ACLs on the network path {path}; "
            f"pick a local directory (ACLs are not reliable on shares)"
        )
    kernel32, _ = _load_apis()
    drive_type = kernel32.GetDriveTypeW(path.anchor or ".")
    if drive_type == DRIVE_REMOTE:
        raise PlatformAclError(
            f"refusing to set ACLs on the remote drive for {path}"
        )
    if drive_type == 0:
        raise PlatformAclError(
            f"cannot verify the filesystem type for {path}; "
            f"the DACL cannot be established"
        )


# --------------------------------------------------------------------------- #
# Reading and verifying DACLs
# --------------------------------------------------------------------------- #


def inspect_dacl(path) -> DaclInfo:
    """Read the effective DACL of *path* (inherited ACEs included)."""
    _require_windows()
    _, advapi32 = _load_apis()
    target = Path(path)
    descriptor = ctypes.c_void_p()
    owner = ctypes.c_void_p()
    dacl = ctypes.c_void_p()
    return_code = advapi32.GetNamedSecurityInfoW(
        str(target),
        SE_FILE_OBJECT,
        OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if return_code != 0:
        raise _win_error(f"GetNamedSecurityInfoW({target})", return_code)
    try:
        control = wintypes.WORD()
        revision = wintypes.DWORD()
        _check(
            bool(
                advapi32.GetSecurityDescriptorControl(
                    descriptor, ctypes.byref(control), ctypes.byref(revision)
                )
            ),
            "GetSecurityDescriptorControl",
        )
        owner_sid = _sid_to_string(owner) if owner else None
        entries = []
        if dacl:
            entries = _parse_acl(dacl)
        return DaclInfo(
            path=str(target),
            is_directory=_looks_like_directory(target),
            protected=bool(control.value & SE_DACL_PROTECTED),
            dacl_present=bool(control.value & SE_DACL_PRESENT),
            owner_sid=owner_sid,
            entries=tuple(entries),
        )
    finally:
        kernel32, _ = _load_apis()
        kernel32.LocalFree(descriptor)


def _looks_like_directory(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _parse_acl(dacl) -> list:
    _, advapi32 = _load_apis()
    # GetAclInformation returns BOOL (not an error code), unlike GetAce,
    # and it rejects a buffer sized exactly to ACL_SIZE_INFORMATION, so
    # hand it a generous buffer and read the struct from its start.
    buffer = ctypes.create_string_buffer(256)
    if not advapi32.GetAclInformation(dacl, buffer, 256, 2):  # AclSizeInformation
        raise _win_error("GetAclInformation")
    info = ctypes.cast(buffer, ctypes.POINTER(_AclSizeInformation)).contents
    entries = []
    for index in range(info.AceCount):
        ace_ptr = ctypes.c_void_p()
        if not advapi32.GetAce(dacl, index, ctypes.byref(ace_ptr)):
            raise _win_error("GetAce")
        header = ctypes.cast(ace_ptr, ctypes.POINTER(_AceHeader)).contents
        base = ace_ptr.value
        mask = wintypes.DWORD.from_address(base + 4).value
        sid_offset = 8
        if header.AceType in (
            ACCESS_ALLOWED_OBJECT_ACE_TYPE,
            ACCESS_DENIED_OBJECT_ACE_TYPE,
        ):
            object_flags = wintypes.DWORD.from_address(base + 8).value
            sid_offset = 12
            if object_flags & 0x01:  # ACE_OBJECT_TYPE_PRESENT
                sid_offset += 16
            if object_flags & 0x02:  # ACE_INHERITED_OBJECT_TYPE_PRESENT
                sid_offset += 16
        sid = _sid_to_string(base + sid_offset)
        entries.append(
            AceInfo(
                sid=sid,
                access_mask=mask,
                ace_type=header.AceType,
                ace_flags=header.AceFlags,
            )
        )
    return entries


def _allowed_sids(user_sid: str) -> frozenset:
    return frozenset({user_sid, SYSTEM_SID, ADMINISTRATORS_SID})


def _mask_is_full(mask: int) -> bool:
    return mask in (FILE_GENERIC_ALL, GENERIC_ALL)


def _effective_sid(entry: AceInfo, info: DaclInfo, user_sid: str) -> Optional[str]:
    """The SID an ACE effectively grants to.

    Windows often stores OWNER RIGHTS instead of the owner's SID in
    inherited ACEs (and CPython's own ``mkdir(0o700)`` does the same).
    When the owner is the current user that ACE *is* the user's entry
    for verification purposes; this module still never creates one.
    """
    if entry.sid == OWNER_RIGHTS_SID and is_current_user_owner(info.owner_sid):
        return user_sid
    return entry.sid


def _user_entry(info: DaclInfo, user_sid: str) -> Optional[AceInfo]:
    for entry in info.entries:
        if entry.kind == "allow" and _effective_sid(entry, info, user_sid) == user_sid:
            return entry
    return None


def _privacy_problems(
    info: DaclInfo,
    *,
    require_protected: bool,
    require_inheritable: bool,
    require_user_write: bool,
) -> list:
    user_sid = current_user_sid()
    allowed = _allowed_sids(user_sid)
    problems = []
    if not info.dacl_present:
        problems.append("the object has no DACL (everyone would have access)")
    if require_protected and not info.protected:
        problems.append("the DACL is not protected from parent inheritance")
    user_entry = None
    for entry in info.entries:
        if entry.kind != "allow":
            problems.append(f"a non-allow ACE for {entry.sid} is present")
            continue
        effective_sid = _effective_sid(entry, info, user_sid)
        if effective_sid in BROAD_SIDS or effective_sid not in allowed:
            problems.append(f"unexpected principal {entry.sid}")
        if not _mask_is_full(entry.access_mask) and (
            entry.access_mask & ~FILE_GENERIC_ALL
        ):
            problems.append(f"unexpected rights {entry.access_mask:#x} for {entry.sid}")
        if effective_sid == user_sid:
            user_entry = entry
    if user_entry is None:
        problems.append("the current user has no ACE")
    elif require_user_write and not (
        (user_entry.access_mask & FILE_GENERIC_WRITE) == FILE_GENERIC_WRITE
        or _mask_is_full(user_entry.access_mask)
    ):
        problems.append("the current user cannot write")
    if require_inheritable and info.is_directory:
        for entry in info.entries:
            if entry.kind == "allow" and not (
                entry.ace_flags & OBJECT_INHERIT_ACE
                and entry.ace_flags & CONTAINER_INHERIT_ACE
            ):
                problems.append(
                    f"the ACE for {entry.sid} does not inherit to new objects"
                )
                break
    return problems


def verify_private_dacl(path, *, is_directory: bool = False) -> DaclInfo:
    """Inspect *path* and require the full private contract.

    Raises :class:`PlatformAclError` naming every deviation. Returns the
    inspected :class:`DaclInfo` when the DACL matches.
    """
    info = inspect_dacl(path)
    problems = _privacy_problems(
        info,
        require_protected=True,
        require_inheritable=is_directory,
        require_user_write=True,
    )
    if not is_current_user_owner(info.owner_sid):
        problems.append(f"owned by {info.owner_sid}, not by the current user")
    if problems:
        raise PlatformAclError(
            f"{path} is not private: " + "; ".join(problems)
        )
    return info


def is_private_directory(path) -> bool:
    """True when *path* is a directory whose effective DACL is private."""
    _require_windows()
    target = Path(path)
    if not target.is_dir():
        return False
    try:
        info = inspect_dacl(target)
    except (OSError, PlatformAclError):
        return False
    return not _privacy_problems(
        info,
        require_protected=False,
        require_inheritable=True,
        require_user_write=True,
    )


# --------------------------------------------------------------------------- #
# Verified-directory cache (stats writer fast path)
# --------------------------------------------------------------------------- #

_VERIFIED_DIRECTORIES = {}


def _cache_key(path: Path):
    try:
        stats = path.stat()
    except OSError:
        return None
    return (str(path), stats.st_dev, stats.st_ino)


def _remember_verified(path: Path) -> None:
    key = _cache_key(path)
    if key is not None:
        _VERIFIED_DIRECTORIES[key[0]] = key


def is_verified_directory(path) -> bool:
    """True when this process already secured and verified *path*.

    The cache is keyed by the directory's identity (device + file index),
    so deleting and recreating the directory invalidates it. It is only
    consulted by the frequent stats writer, which may then rely on the
    directory's protected inheritable DACL instead of re-securing every
    temporary file.
    """
    _require_windows()
    target = Path(path)
    key = _cache_key(target)
    if key is None:
        return False
    return _VERIFIED_DIRECTORIES.get(key[0]) == key


# --------------------------------------------------------------------------- #
# Applying DACLs
# --------------------------------------------------------------------------- #


def _apply_sddl(path: Path, sddl: str) -> None:
    _, advapi32 = _load_apis()
    with _security_descriptor(sddl) as descriptor:
        _check(
            bool(
                advapi32.SetFileSecurityW(
                    str(path),
                    DACL_SECURITY_INFORMATION
                    | PROTECTED_DACL_SECURITY_INFORMATION,
                    descriptor,
                )
            ),
            f"SetFileSecurityW({path})",
        )


def _check_owner(path: Path, info: DaclInfo) -> None:
    if not is_current_user_owner(info.owner_sid):
        raise PermissionError(
            f"{path} is owned by {info.owner_sid or 'an unknown account'}, "
            f"not by the current user; refusing to change its ACL "
            f"(ownership is never taken)"
        )


def _create_directory(path: Path, sddl: str) -> None:
    kernel32, _ = _load_apis()
    with _security_descriptor(sddl) as descriptor:
        attributes = _SecurityAttributes(
            ctypes.sizeof(_SecurityAttributes), descriptor, False
        )
        if kernel32.CreateDirectoryW(str(path), ctypes.byref(attributes)):
            return
        code = ctypes.get_last_error()
    if code == ERROR_ALREADY_EXISTS:
        raise FileExistsError(code, f"the directory already exists: {path}")
    raise _win_error(f"CreateDirectoryW({path})", code)


def ensure_app_directory(path) -> Path:
    """Create or secure an application-owned directory.

    Only the leaf directory is created; the parent must already exist.
    An existing directory is re-secured only when it is owned by the
    current user, and its final DACL is always verified. Returns the
    resolved path.
    """
    _require_windows()
    target = Path(path)
    _check_local_filesystem(target)
    parent = target.parent
    if not parent.is_dir():
        raise PlatformAclError(
            f"cannot create the application directory {target}: "
            f"its parent {parent} does not exist; refusing to create "
            f"intermediate directories"
        )
    resolved_parent = parent.resolve()
    final = resolved_parent / target.name
    if not target.name:
        raise PlatformAclError(f"refusing to secure the root path {target}")

    if final.exists():
        if _is_reparse_point(final):
            raise PlatformAclError(
                f"refusing to follow the reparse point at {final}; "
                f"secure the real application directory instead"
            )
        if not final.is_dir():
            raise PlatformAclError(f"{final} exists and is not a directory")
        info = inspect_dacl(final)
        _check_owner(final, info)
        problems = _privacy_problems(
            info,
            require_protected=True,
            require_inheritable=True,
            require_user_write=True,
        )
        if problems:
            _apply_sddl(final, _directory_sddl(current_user_sid()))
    else:
        try:
            _create_directory(final, _directory_sddl(current_user_sid()))
        except FileExistsError:
            return ensure_app_directory(final)
    verify_private_dacl(final, is_directory=True)
    _remember_verified(final)
    return final


def ensure_directory_for_write(path) -> Path:
    """Ensure a custom parent directory exists for a Python-written file.

    An existing directory is left completely untouched (only reparse
    points are refused). A missing directory is created as a single
    protected leaf, and only when its immediate parent already exists.
    """
    _require_windows()
    target = Path(path)
    _check_local_filesystem(target)
    _check_no_reparse(target)
    if target.exists():
        if not target.is_dir():
            raise PlatformAclError(f"{target} exists and is not a directory")
        return target
    parent = target.parent
    if not parent.is_dir():
        raise PlatformAclError(
            f"cannot create {target}: its parent {parent} does not exist; "
            f"refusing to create intermediate directories"
        )
    resolved_parent = parent.resolve()
    final = resolved_parent / target.name
    if _is_reparse_point(final):
        raise PlatformAclError(f"refusing to follow the reparse point at {final}")
    _create_directory(final, _directory_sddl(current_user_sid()))
    verify_private_dacl(final, is_directory=True)
    _remember_verified(final)
    return target


def secure_existing_file(path) -> Path:
    """Apply the private file DACL to an existing application-owned file.

    Ownership is preserved. A file that already carries a protected
    private DACL (only the user, SYSTEM and Administrators, however
    tight) is left exactly as it is, so an explicitly tightened file is
    never widened; a merely inherited private DACL is replaced with the
    intended protected one.
    """
    _require_windows()
    target = Path(path)
    _check_local_filesystem(target)
    _check_no_reparse(target)
    if not target.is_file():
        raise FileNotFoundError(f"no such file: {target}")
    info = inspect_dacl(target)
    _check_owner(target, info)
    problems = _privacy_problems(
        info,
        require_protected=True,
        require_inheritable=False,
        require_user_write=False,
    )
    needs_user = _user_entry(info, current_user_sid()) is None
    if problems or needs_user:
        _apply_sddl(target, _file_sddl(current_user_sid()))
        verify_private_dacl(target, is_directory=False)
    return target


def secure_existing_files(directory, patterns) -> list:
    """Secure known files directly inside *directory* (never recursive).

    Missing files are skipped. Returns the secured paths; raises on the
    first file whose ownership or path safety cannot be established.
    """
    _require_windows()
    base = Path(directory)
    secured = []
    if not base.is_dir():
        return secured
    for pattern in patterns:
        if "*" in pattern or "?" in pattern:
            candidates = sorted(base.glob(pattern))
        else:
            single = base / pattern
            candidates = [single] if single.exists() else []
        for candidate in candidates:
            if candidate.is_file():
                secure_existing_file(candidate)
                secured.append(candidate)
    return secured


def require_private_directory_for_state(path) -> Path:
    """Require a directory safe for Lua-created state files.

    Lua cannot set a DACL, so the state file inherits whatever this
    directory grants. The directory must effectively grant access only
    to the user, SYSTEM and Administrators, with inheritance to new
    files, and the user must be able to write. The directory's own ACL
    is never modified here. Raises naming the unsafe directory.
    """
    _require_windows()
    target = Path(path)
    _check_local_filesystem(target)
    _check_no_reparse(target)
    if not target.exists():
        raise PlatformAclError(
            f"the state directory {target} does not exist; "
            f"create it with the application first"
        )
    if not target.is_dir():
        raise PlatformAclError(f"{target} is not a directory")
    info = inspect_dacl(target)
    problems = _privacy_problems(
        info,
        require_protected=False,
        require_inheritable=True,
        require_user_write=True,
    )
    if problems:
        raise PlatformAclError(
            f"{target} is not private enough for a Lua state file "
            f"(mpv cannot set its own ACL): " + "; ".join(problems)
        )
    return target


# --------------------------------------------------------------------------- #
# Private temporary files
# --------------------------------------------------------------------------- #


@contextmanager
def open_private_temp_file(path) -> Iterator:
    """Open *path* for writing with the private DACL already applied.

    The file is created with a restrictive, protected security
    descriptor, so it is private from the first byte and stays private
    when ``os.replace`` installs it as the destination. The descriptor
    is verified before the caller writes anything. A stale temporary
    file owned by the current user is removed first; a reparse point or
    a file owned by someone else is refused rather than truncated.
    """
    _require_windows()
    import msvcrt

    kernel32, _ = _load_apis()
    target = Path(path)
    _check_local_filesystem(target)
    _check_no_reparse(target)
    if target.exists():
        if not target.is_file():
            raise PlatformAclError(f"{target} exists and is not a file")
        info = inspect_dacl(target)
        _check_owner(target, info)
        target.unlink()

    handle = None
    file_object = None
    with _security_descriptor(_file_sddl(current_user_sid())) as descriptor:
        attributes = _SecurityAttributes(
            ctypes.sizeof(_SecurityAttributes), descriptor, False
        )
        created = kernel32.CreateFileW(
            str(target),
            GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            ctypes.byref(attributes),
            CREATE_NEW,
            FILE_ATTRIBUTE_NORMAL,
            None,
        )
        invalid = ctypes.c_void_p(-1).value
        if not created or created == invalid:
            raise _win_error(f"CreateFileW({target})")
        handle = created
        try:
            verify_private_dacl(target, is_directory=False)
            file_descriptor = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
            handle = None  # ownership transferred to the file descriptor
            file_object = os.fdopen(file_descriptor, "wb")
        except BaseException:
            if handle is not None:
                kernel32.CloseHandle(handle)
                handle = None
            try:
                target.unlink()
            except OSError:
                pass
            raise
    try:
        yield file_object
    finally:
        if file_object is not None:
            file_object.close()
        if handle is not None:
            kernel32.CloseHandle(handle)


__all__ = [
    "PlatformAclError",
    "AceInfo",
    "DaclInfo",
    "BROAD_SIDS",
    "CONFIG_FILE_NAMES",
    "RUNTIME_FILE_PATTERNS",
    "current_user_sid",
    "is_current_user_owner",
    "ensure_app_directory",
    "ensure_directory_for_write",
    "secure_existing_file",
    "secure_existing_files",
    "inspect_dacl",
    "verify_private_dacl",
    "is_private_directory",
    "is_verified_directory",
    "open_private_temp_file",
    "require_private_directory_for_state",
]
