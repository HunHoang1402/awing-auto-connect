"""Windows Job Object that reaps browser children if the app dies abruptly."""

from __future__ import annotations

import atexit
import ctypes
import os
import threading
from typing import Any

# Window SDK flags (JOBOBJECT_EXTENDED_LIMIT_INFORMATION).
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
# CreateProcess flag used by the updater so its installer survives app exit.
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


class _JobObjectBasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount",
        "WriteOperationCount",
        "OtherOperationCount",
        "ReadTransferCount",
        "WriteTransferCount",
        "OtherTransferCount",
    )]


class _JobObjectExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobObjectBasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _load_kernel32() -> Any | None:
    if os.name != "nt":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    return kernel32


class ProcessTreeJob:
    """Assign this process to a kill-on-close Job Object for its whole lifetime.

    All descendants (msedgedriver and the Edge fallback it spawns) inherit the
    job automatically, so Windows terminates them when the app process exits —
    including a hard kill via Task Manager that skips Python cleanup. Children
    explicitly created with CREATE_BREAKAWAY_FROM_JOB (the update installer)
    are not part of the job.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handle: int | None = None
        self._api: Any | None = None
        self._active = False
        self._error = ""

    @property
    def active(self) -> bool:
        return self._active

    @property
    def error(self) -> str:
        return self._error

    def activate(self, kernel32: Any | None = None) -> bool:
        with self._lock:
            if self._active:
                return True
            api = _load_kernel32() if kernel32 is None else kernel32
            if api is None:
                self._error = "Job Object requires Windows"
                return False

            handle = api.CreateJobObjectW(None, None)
            if not handle:
                self._error = f"CreateJobObjectW failed ({ctypes.get_last_error()})"
                return False

            info = _JobObjectExtendedLimitInformation()
            info.BasicLimitInformation.LimitFlags = (
                JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK
            )
            if not api.SetInformationJobObject(
                ctypes.c_void_p(handle),
                JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                self._error = f"SetInformationJobObject failed ({ctypes.get_last_error()})"
                api.CloseHandle(ctypes.c_void_p(handle))
                return False

            if not api.AssignProcessToJobObject(ctypes.c_void_p(handle), api.GetCurrentProcess()):
                self._error = f"AssignProcessToJobObject failed ({ctypes.get_last_error()})"
                api.CloseHandle(ctypes.c_void_p(handle))
                return False

            self._handle = handle
            self._api = api
            self._active = True
            self._error = ""
            atexit.register(self.close)
            return True

    def close(self) -> None:
        """Close the job handle; on normal exit this also terminates leftovers."""
        with self._lock:
            handle, self._handle = self._handle, None
            api, self._api = self._api, None
            self._active = False
        if handle is not None and api is not None:
            api.CloseHandle(ctypes.c_void_p(handle))


_JOB = ProcessTreeJob()


def activate_job_object() -> bool:
    """Activate the process-wide Job Object (best effort, idempotent)."""
    return _JOB.activate()


def job_object_active() -> bool:
    return _JOB.active


def job_object_error() -> str:
    return _JOB.error
