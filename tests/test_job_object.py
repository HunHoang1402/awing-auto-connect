"""Tests for the Windows Job Object that reaps leftover Edge children."""

from __future__ import annotations

import ctypes

from app import job_object
from app.job_object import (
    CREATE_BREAKAWAY_FROM_JOB,
    JOB_OBJECT_LIMIT_BREAKAWAY_OK,
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    ProcessTreeJob,
)


class FakeKernel32:
    def __init__(
        self,
        *,
        create_ok: bool = True,
        set_ok: bool = True,
        assign_ok: bool = True,
    ) -> None:
        self.create_ok = create_ok
        self.set_ok = set_ok
        self.assign_ok = assign_ok
        self.create_calls = 0
        self.set_calls: list[tuple[int, int]] = []
        self.assign_calls: list[tuple[int | None, int | None]] = []
        self.closed: list[int | None] = []
        self.limit_flags = 0

    def CreateJobObjectW(self, attributes, name):
        self.create_calls += 1
        return 0x1234 if self.create_ok else None

    def SetInformationJobObject(self, h_job, info_class, info_ptr, info_length):
        info = ctypes.cast(info_ptr, ctypes.POINTER(job_object._JobObjectExtendedLimitInformation)).contents
        self.set_calls.append((info_class, info_length))
        self.limit_flags = info.BasicLimitInformation.LimitFlags
        return int(self.set_ok)

    def AssignProcessToJobObject(self, h_job, h_process):
        self.assign_calls.append((h_job.value, h_process.value))
        return int(self.assign_ok)

    def GetCurrentProcess(self):
        return ctypes.c_void_p(-1)

    def CloseHandle(self, handle):
        self.closed.append(handle.value)
        return 1


def test_activate_sets_kill_on_close_and_assigns_current_process():
    api = FakeKernel32()
    job = ProcessTreeJob()
    assert job.activate(api) is True
    assert job.active is True
    assert api.create_calls == 1
    assert api.limit_flags == (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK)
    assert api.set_calls == [
        (job_object.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.sizeof(job_object._JobObjectExtendedLimitInformation))
    ]
    assert api.assign_calls == [(0x1234, ctypes.c_void_p(-1).value)]
    assert api.closed == []
    assert job.activate(api) is True
    assert api.create_calls == 1  # idempotent
    job.close()
    assert job.active is False
    assert api.closed == [0x1234]
    job.close()  # safe to call twice
    assert api.closed == [0x1234]


def test_activate_fails_cleanly_when_api_call_fails():
    create_failed = FakeKernel32(create_ok=False)
    job = ProcessTreeJob()
    assert job.activate(create_failed) is False
    assert job.active is False
    assert create_failed.assign_calls == []
    assert "CreateJobObjectW" in job.error

    set_failed = FakeKernel32(set_ok=False)
    job = ProcessTreeJob()
    assert job.activate(set_failed) is False
    assert set_failed.closed == [0x1234]

    assign_failed = FakeKernel32(assign_ok=False)
    job = ProcessTreeJob()
    assert job.activate(assign_failed) is False
    assert assign_failed.closed == [0x1234]
    assert "AssignProcessToJobObject" in job.error


def test_activate_without_windows_api_is_noop(monkeypatch):
    monkeypatch.setattr(job_object, "_load_kernel32", lambda: None)
    job = ProcessTreeJob()
    assert job.activate() is False
    assert job.active is False
    assert "Windows" in job.error


def test_installer_breakaway_flag_differs_from_job_limits():
    assert CREATE_BREAKAWAY_FROM_JOB == 0x01000000
    assert not CREATE_BREAKAWAY_FROM_JOB & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE


def _isolate_main(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "enable_dpi_awareness", lambda: None)
    monkeypatch.setattr(main, "acquire_single_instance_mutex", lambda: 1)
    monkeypatch.setattr(main, "release_single_instance_mutex", lambda handle: None)
    return main


def test_main_activates_job_object_before_run_web_ui(monkeypatch):
    main = _isolate_main(monkeypatch)
    calls: list[str] = []
    monkeypatch.setattr(main, "activate_job_object", lambda: (calls.append("job"), True)[1])
    monkeypatch.setattr(main, "run_web_ui", lambda **kwargs: (calls.append("ui"), 0)[1])
    assert main.main([]) == 0
    assert calls == ["job", "ui"]


def test_main_warns_when_job_object_fails(monkeypatch, capsys):
    main = _isolate_main(monkeypatch)
    monkeypatch.setattr(main, "activate_job_object", lambda: False)
    monkeypatch.setattr(main, "run_web_ui", lambda **kwargs: 0)
    assert main.main([]) == 0
    assert "Job Object" in capsys.readouterr().err
