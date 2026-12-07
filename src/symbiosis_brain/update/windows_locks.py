"""Read-only preflight for Windows package/profile writes; never stop a process."""

import ctypes
from ctypes import wintypes
from pathlib import Path


class _UniqueProcess(ctypes.Structure):
    _fields_ = [("pid", wintypes.DWORD), ("started", wintypes.FILETIME)]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [("process", _UniqueProcess), ("app", wintypes.WCHAR * 256), ("service", wintypes.WCHAR * 64),
                ("type", wintypes.UINT), ("status", wintypes.ULONG), ("session", wintypes.DWORD),
                ("restartable", wintypes.BOOL)]


def blocking_files(paths: set[Path]) -> tuple[str, ...]:
    files = sorted({str(p) for p in paths if p.is_file()})
    if not files:
        return ()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    rm = ctypes.WinDLL("rstrtmgr")
    rm.RmStartSession.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, wintypes.LPWSTR]
    rm.RmRegisterResources.argtypes = [wintypes.DWORD, wintypes.UINT, ctypes.POINTER(wintypes.LPCWSTR),
                                      wintypes.UINT, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p]
    rm.RmGetList.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT),
                             ctypes.POINTER(_ProcessInfo), ctypes.POINTER(wintypes.DWORD)]
    rm.RmEndSession.argtypes = [wintypes.DWORD]
    rm.RmEndSession.restype = wintypes.DWORD
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    session = wintypes.DWORD()
    key = ctypes.create_unicode_buffer(33)
    if (rc := rm.RmStartSession(ctypes.byref(session), 0, key)) != 0:
        return (f"Windows consumer inspection unavailable ({rc}); nothing was updated",)
    try:
        names = (wintypes.LPCWSTR * len(files))(*files)
        if (rc := rm.RmRegisterResources(session, len(files), names, 0, None, 0, None)) != 0:
            return (f"Windows could not inspect consumers ({rc}); nothing was updated",)
        needed = wintypes.UINT()
        count = wintypes.UINT()
        reason = wintypes.DWORD()
        rc = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(reason))
        if rc == 234 and 0 < needed.value <= 4096:
            count.value = needed.value
            processes = (_ProcessInfo * count.value)()
            rc = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), processes, ctypes.byref(reason))
            if rc == 0:
                return tuple(f"Close {p.app or 'process'} (PID {p.process.pid})" for p in processes[:count.value])
        if rc:
            return (f"Windows could not establish a stable consumer list ({rc}); nothing was updated",)
        blocked = []
        for path in files:
            # Request DELETE access without opening/closing the file's contents or
            # asking the OS to delete it. Sharing violations block replacement.
            handle = kernel.CreateFileW(path, 0x10000, 0x7, None, 3, 0, None)
            if handle == ctypes.c_void_p(-1).value:
                blocked.append(f"Cannot replace {path} (Windows error {ctypes.get_last_error()})")
            else:
                kernel.CloseHandle(handle)
        return tuple(blocked)
    finally:
        rm.RmEndSession(session)
