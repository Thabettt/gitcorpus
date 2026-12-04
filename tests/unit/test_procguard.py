from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib import procguard
from lib.procguard import contain_process_tree

windows_only = pytest.mark.skipif(os.name != "nt", reason="windows job object containment")

_REPO_ROOT = Path(__file__).resolve().parents[2]
_JOB = 0x1234
_CURRENT_PROCESS = 0x5678


class _FakeFn:
    """A kernel32 export: callable, and accepts restype/argtypes like ctypes does."""

    def __init__(self, impl):
        self._impl = impl
        self.restype = None
        self.argtypes = None

    def __call__(self, *args):
        return self._impl(*args)


class _FakeKernel32:
    def __init__(self, *, job=_JOB, configure=True, assign=True):
        self.calls: list[tuple] = []
        self.limit_flags: list[int] = []
        self.CreateJobObjectW = _FakeFn(lambda *args: self._record("create", job, *args))
        self.SetInformationJobObject = _FakeFn(lambda *args: self._configure(configure, *args))
        self.AssignProcessToJobObject = _FakeFn(lambda *args: self._record("assign", assign, *args))
        self.GetCurrentProcess = _FakeFn(lambda: _CURRENT_PROCESS)
        self.CloseHandle = _FakeFn(lambda *args: self._record("close", True, *args))

    def _record(self, name, result, *args):
        self.calls.append((name, *args))
        return result

    def _configure(self, result, job, info_class, info_ref, size):
        info = info_ref._obj
        self.limit_flags.append(info.BasicLimitInformation.LimitFlags)
        assert info_class == procguard._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION
        assert size == ctypes.sizeof(procguard._ExtendedLimitInformation)
        return self._record("configure", result, job)


@pytest.fixture()
def fake_windows(monkeypatch):
    """Run contain_process_tree's Windows branch against a scripted kernel32."""

    def install(kernel32: _FakeKernel32) -> list[tuple[str, bool]]:
        loads: list[tuple[str, bool]] = []

        def win_dll(name, use_last_error=False):
            loads.append((name, use_last_error))
            return kernel32

        monkeypatch.setattr(procguard, "os", SimpleNamespace(name="nt"))
        monkeypatch.setattr(procguard.ctypes, "WinDLL", win_dll, raising=False)
        return loads

    monkeypatch.setattr(procguard, "_handle", None)
    return install


def test_contain_process_tree_is_a_no_op_off_windows(monkeypatch):
    monkeypatch.setattr(procguard, "_handle", None)
    monkeypatch.setattr(procguard, "os", SimpleNamespace(name="posix"))
    assert contain_process_tree() is False
    assert procguard._handle is None


def test_contain_process_tree_binds_a_kill_on_close_job(fake_windows):
    kernel32 = _FakeKernel32()
    loads = fake_windows(kernel32)
    assert contain_process_tree() is True
    assert procguard._handle == _JOB
    assert loads == [("kernel32", True)]
    assert kernel32.limit_flags == [procguard._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE]
    assert kernel32.calls == [
        ("create", None, None),
        ("configure", _JOB),
        ("assign", _JOB, _CURRENT_PROCESS),
    ]
    # The handle is held for the process lifetime: a second call is a no-op.
    assert contain_process_tree() is True
    assert loads == [("kernel32", True)]


def test_contain_process_tree_reports_a_refused_job_creation(fake_windows):
    kernel32 = _FakeKernel32(job=0)
    fake_windows(kernel32)
    assert contain_process_tree() is False
    assert procguard._handle is None
    assert [call[0] for call in kernel32.calls] == ["create"]


@pytest.mark.parametrize(
    ("configure", "assign", "steps"),
    [
        (False, True, ["create", "configure", "close"]),
        (True, False, ["create", "configure", "assign", "close"]),
    ],
)
def test_contain_process_tree_closes_the_job_when_setup_fails(
    fake_windows, configure, assign, steps
):
    kernel32 = _FakeKernel32(configure=configure, assign=assign)
    fake_windows(kernel32)
    assert contain_process_tree() is False
    assert procguard._handle is None
    assert [call[0] for call in kernel32.calls] == steps
    assert kernel32.calls[-1] == ("close", _JOB)


@windows_only
def test_contain_process_tree_is_idempotent():
    assert contain_process_tree() is True
    assert contain_process_tree() is True


@windows_only
def test_killed_parent_leaves_no_orphaned_grandchild(tmp_path):
    script = tmp_path / "contained_parent.py"
    script.write_text(
        "import subprocess\n"
        "import sys\n"
        "import time\n"
        "\n"
        "from lib.procguard import contain_process_tree\n"
        "\n"
        "assert contain_process_tree()\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(300)\n",
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": str(_REPO_ROOT / "src")}
    parent = subprocess.Popen(
        [sys.executable, str(script)], stdout=subprocess.PIPE, text=True, env=env
    )
    grandchild_pid = 0
    try:
        line = parent.stdout.readline().strip() if parent.stdout else ""
        assert line, "contained parent never reported its child pid"
        grandchild_pid = int(line)
        subprocess.run(
            ["taskkill", "/F", "/PID", str(parent.pid)], check=False, capture_output=True
        )
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            listing = subprocess.run(
                ["tasklist", "/FI", f"PID eq {grandchild_pid}"],
                check=False,
                capture_output=True,
                text=True,
            )
            if str(grandchild_pid) not in listing.stdout:
                return
            time.sleep(0.5)
        pytest.fail(
            f"grandchild pid {grandchild_pid} survived the hard kill of its contained parent"
        )
    finally:
        if grandchild_pid:
            subprocess.run(
                ["taskkill", "/F", "/PID", str(grandchild_pid)],
                check=False,
                capture_output=True,
            )
        parent.kill()
