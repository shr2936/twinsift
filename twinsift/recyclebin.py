"""Move a folder to the Windows Recycle Bin through the shell API.

Guard rails, because the shell can delete permanently when it cannot recycle:
only fixed local drives, only up to a size limit, and FOF_WANTNUKEWARNING so
Windows asks before destroying anything.
"""
from __future__ import annotations

import ctypes
import os

MAX_RECYCLE_BYTES = 1024**3  # larger batches stay in quarantine

_FO_DELETE = 3
_FOF_SILENT = 0x0004
_FOF_ALLOWUNDO = 0x0040
_FOF_NOERRORUI = 0x0400
_FOF_WANTNUKEWARNING = 0x4000
_DRIVE_FIXED = 3


def send_to_recycle_bin(path: str) -> None:
    if os.name != "nt":
        raise OSError("The Recycle Bin option is only available on Windows.")
    from ctypes import wintypes

    path = os.path.abspath(path)
    drive = os.path.splitdrive(path)[0] + "\\"
    if ctypes.windll.kernel32.GetDriveTypeW(drive) != _DRIVE_FIXED:
        raise OSError("This drive may not have a Recycle Bin; the files stay in quarantine.")
    total = sum(os.path.getsize(os.path.join(folder, name))
                for folder, _, names in os.walk(path) for name in names)
    if total > MAX_RECYCLE_BYTES:
        raise OSError("Batch is over 1 GB, which the Recycle Bin might not hold; kept in quarantine.")

    class Operation(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort),
                    ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR)]

    # pFrom is a list ending in two nulls; ctypes adds the second one.
    operation = Operation(None, _FO_DELETE, path + "\0", None,
                          _FOF_ALLOWUNDO | _FOF_WANTNUKEWARNING | _FOF_SILENT | _FOF_NOERRORUI,
                          False, None, None)
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if code or operation.fAnyOperationsAborted:
        raise OSError(f"Windows did not recycle the folder (code {code}); it stays in quarantine.")
