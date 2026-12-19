"""Run one process group inside a worker lease, independent of any browser session."""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import httpx

from .artifacts import receipt
from .models import Finish, Heartbeat, Job
from .tasks import Invocation, Task, TaskContext

log = logging.getLogger(__name__)
Renew = Callable[[Heartbeat], Job]


class _CancelledError(Exception):
    pass


class _LeaseEndedError(Exception):
    pass


class Lease:
    """Renew even while preparing a large library or hashing a checkpoint."""

    def __init__(
        self, token: str, seconds: int, renew: Renew, shutdown: threading.Event | None = None
    ):
        self.shutdown = shutdown
        self.token = token
        self.interval = min(seconds / 3, 5)
        self.deadline = time.monotonic() + seconds
        self.seconds = seconds
        self.renew = renew
        self.stage = "preparing"
        self.invocation: Invocation | None = None
        self.done = threading.Event()
        self.interrupted = threading.Event()
        self.failure: Exception | None = None

    def check(self) -> None:
        if self.shutdown is not None and self.shutdown.is_set():
            raise InterruptedError
        if self.failure:
            raise self.failure
        if time.monotonic() >= self.deadline:
            raise _LeaseEndedError

    def beat(self) -> None:
        progress, metrics = 0.0, None
        if self.invocation and self.invocation.observe:
            progress, metrics = self.invocation.observe()
        start = time.monotonic()
        job = self.renew(
            Heartbeat(lease_token=self.token, stage=self.stage, progress=progress, metrics=metrics)
        )
        if job.cancel_requested:
            raise _CancelledError
        if job.status != "running":
            raise _LeaseEndedError
        self.deadline = start + self.seconds

    @contextmanager
    def monitor(self) -> Iterator[None]:
        """Join the renewer before sending any terminal receipt."""
        self.beat()
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="lease") as pool:
            pool.submit(self.watch)
            try:
                yield
            finally:
                self.done.set()
        self.check()

    def watch(self) -> None:
        try:
            while not self.done.wait(self.interval):
                self.check()
                try:
                    self.beat()
                except httpx.TransportError:
                    self.check()
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code < 500:
                        raise _LeaseEndedError from exc
        except Exception as exc:
            self.failure = exc
            self.interrupted.set()


def _stop(process: subprocess.Popen) -> None:
    """Always reap our group, even after its leader exited successfully."""
    if os.name != "posix":
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            process.poll()
            try:
                os.killpg(process.pid, 0)
            except PermissionError:
                # Darwin may briefly report EPERM while reaping an orphaned group.
                pass
            time.sleep(0.05)
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    finally:
        process.wait()


def _await_slot(ready: Callable[[], bool], lease: Lease) -> bool:
    """Give a briefly busy allocation time to settle without launching a child."""
    deadline = time.monotonic() + 30
    while not ready():
        lease.stage = "waiting_slot"
        lease.check()
        if time.monotonic() >= deadline:
            return False
        lease.interrupted.wait(1)
    return True


def _execute(
    invocation: Invocation, directory: Path, device: str, lease: Lease, timeout: int
) -> None:
    # Never inherit service secrets, login tokens, proxy settings or development hooks.
    keep = ("PATH", "HOME", "SYSTEMROOT", "LANG", "TMPDIR", "LD_LIBRARY_PATH", "XDG_CONFIG_HOME")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env.update(invocation.environment)
    env.update(CUDA_VISIBLE_DEVICES=device, OMP_NUM_THREADS="4", PYTHONUNBUFFERED="1")
    lease.check()
    deadline = time.monotonic() + timeout
    with (directory / "worker.log").open("xb") as output:
        process = subprocess.Popen(
            invocation.argv,
            cwd=invocation.cwd or directory,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=os.name == "posix",
        )
        try:
            while process.poll() is None:
                lease.check()
                if time.monotonic() >= deadline:
                    raise TimeoutError
                lease.interrupted.wait(0.2)
            if process.returncode:
                raise ChildProcessError
        finally:
            _stop(process)


def execute(
    task: Task,
    context: TaskContext,
    lease: Lease,
    *,
    device: str,
    timeout: int,
    ready: Callable[[], bool],
) -> Finish:
    """A failed task returns an opaque code. Paths and child logs stay on the node."""
    try:
        with lease.monitor():
            try:
                invocation = task(context)
            except (ValueError, KeyError):
                return Finish(lease_token=lease.token, status="failed", error_code="INVALID_TASK")
            lease.check()
            if not _await_slot(ready, lease):
                return Finish(lease_token=lease.token, status="failed", error_code="SLOT_BUSY")
            lease.invocation = invocation
            lease.stage = "executing"
            _execute(invocation, context.output, device, lease, timeout)
            lease.stage = "verifying"
            lease.check()
            if invocation.finalize:
                invocation.finalize(context.output)
            artifacts = [receipt(context.output, name) for name in invocation.outputs]
        lease.beat()
        return Finish(lease_token=lease.token, status="succeeded", artifacts=artifacts)
    except _CancelledError:
        return Finish(lease_token=lease.token, status="cancelled")
    except (_LeaseEndedError, httpx.HTTPError):
        code = "LEASE_INTERRUPTED"
    except TimeoutError:
        code = "TIMEOUT"
    except InterruptedError:
        code = "WORKER_SHUTDOWN"
    except (KeyError, ValueError):
        code = "INVALID_OUTPUT" if lease.stage == "verifying" else "INVALID_RESPONSE"
    except Exception as exc:
        log.error("Task failed (%s)", type(exc).__name__)
        code = "EXECUTION_FAILED"
    return Finish(lease_token=lease.token, status="failed", error_code=code)
