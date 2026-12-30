"""Colab VMs, background jobs and the watchdog that shuts idle VMs down.

Starting a VM and running code can outlast an MCP call, so both are jobs: the call waits up to MAX_WAIT_S and, if the job is still
going, returns an id for `job_result`.
"""
import logging
import os
import re
import secrets
import signal
import sqlite3
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import cli, config, kernel
from .config import UserError

log = logging.getLogger("colab_agent_mcp.machines")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,40}")
_JOB = re.compile(r"[0-9a-f]{8}")
_lock = threading.RLock()
_finished: dict[str, threading.Event] = {}
_processes: dict[str, subprocess.Popen] = {}
_failed_stops: set[str] = set()
_watchdog: threading.Thread | None = None


@contextmanager
def _db():
    con = sqlite3.connect(config.DB, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


def start_service(watch: bool = True) -> None:
    global _watchdog
    config.JOBS.mkdir(parents=True, exist_ok=True)
    cli.prepare()
    now = time.time()
    with _db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS machines (name TEXT PRIMARY KEY, gpu TEXT, created REAL, last_used REAL,"
                  " external INTEGER NOT NULL DEFAULT 0)")
        c.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, kind TEXT, machine TEXT, state TEXT, rc INTEGER,"
                  " started REAL, ended REAL, note TEXT)")
        # After a restart the local process is gone, but a VM that was starting may be up: put it under the watchdog.
        for r in c.execute("SELECT machine FROM jobs WHERE kind='start' AND state='running'").fetchall():
            c.execute("INSERT OR IGNORE INTO machines (name, gpu, created, last_used) VALUES (?,?,?,?)", (r["machine"], "?", now, now))
        c.execute("UPDATE jobs SET state='interrupted', ended=?, note='the server restarted' WHERE state='running'", (now,))
    if watch and _watchdog is None:
        _watchdog = threading.Thread(target=_watch, daemon=True, name="watchdog")
        _watchdog.start()


def healthy() -> bool:
    return _watchdog is not None and _watchdog.is_alive() and not _failed_stops


# --- registry -----------------------------------------------------------------

def _check_name(name: str) -> str:
    if not _NAME.fullmatch(name or "") or name == "colab":  # the CLI prefixes its own messages with "[colab]"
        raise UserError("invalid machine name: use letters, digits, - and _ (up to 41)")
    return name


def names() -> list[str]:
    with _db() as c:
        return [r["name"] for r in c.execute("SELECT name FROM machines ORDER BY created")]


def _resolve(name: str | None) -> str:
    running = names()
    if name:
        if _check_name(name) not in running:
            raise UserError(f"machine '{name}' is not running.\nnext: `machine` with action=start, or check `status`")
        return name
    if not running:
        raise UserError("no machine is running.\nnext: `machine` with action=start")
    if len(running) > 1:
        raise UserError(f"more than one machine is running ({', '.join(running)}); say which one in `machine`")
    return running[0]


def _register(name: str, gpu: str, external: bool = False) -> None:
    now = time.time()
    with _db() as c:
        c.execute("INSERT OR REPLACE INTO machines VALUES (?,?,?,?,?)", (name, gpu, now, now, int(external)))


def _unregister(name: str) -> None:
    with _db() as c:
        c.execute("DELETE FROM machines WHERE name=?", (name,))


def touch(name: str) -> None:
    """Marks the machine as used now, which postpones the idle shutdown."""
    with _db() as c:
        c.execute("UPDATE machines SET last_used=? WHERE name=?", (time.time(), name))


def _busy(name: str) -> str | None:
    with _db() as c:
        r = c.execute("SELECT id FROM jobs WHERE machine=? AND state='running'", (name,)).fetchone()
    return r["id"] if r else None


# --- jobs ---------------------------------------------------------------------

def _log_path(job: str) -> Path:
    return config.JOBS / f"{job}.log"


def _output(job: str) -> str:
    path = _log_path(job)
    return cli.clean(path.read_bytes().decode("utf-8", "replace")).strip() if path.is_file() else ""


def _job(job: str) -> sqlite3.Row | None:
    with _db() as c:
        return c.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()


def _new_job(kind: str, machine: str, command_for, when_done=None, resend: bool = False) -> str:
    """Runs a command in the background. `command_for(job)` builds it; `when_done(job, rc)` returns a note for the caller."""
    with _lock:
        if running := _busy(machine):
            raise UserError(f"machine '{machine}' is busy with job {running}.\nnext: `job_result` with that id")
        job = secrets.token_hex(4)
        command = command_for(job)
        with _db() as c:
            c.execute("INSERT INTO jobs VALUES (?,?,?,'running',NULL,?,NULL,NULL)", (job, kind, machine, time.time()))
        _finished[job] = threading.Event()
    threading.Thread(target=_work, args=(job, machine, command, when_done, resend), daemon=True, name=f"job-{job}").start()
    return job


def _work(job: str, machine: str, command: list[str], when_done, resend: bool) -> None:
    rc, note = 1, None
    try:
        rc, warning = _run_command(job, machine, command, resend)
        note = "\n".join(n for n in (warning, when_done(job, rc) if when_done else None) if n) or None
    except UserError as e:
        note = str(e)
    except Exception as e:
        log.exception("job %s failed", job)
        note = f"internal error ({type(e).__name__})"
    finally:
        _processes.pop(job, None)
        try:
            touch(machine)
            with _db() as c:
                c.execute("UPDATE jobs SET state=?, rc=?, ended=?, note=? WHERE id=? AND state='running'",
                          ("ok" if rc == 0 else "error", rc, time.time(), note, job))
        finally:
            _finished[job].set()
        log.info("job=%s machine=%s rc=%s", job, machine, rc)


def _run_command(job: str, machine: str, command: list[str], resend: bool) -> tuple[int, str | None]:
    """With `resend`, code that never reached the VM is sent again; if only the answer was lost, it stops and says so."""
    for attempt in range(config.RESENDS + 1):
        started, previous = time.time(), None
        with open(_log_path(job), "wb") as f:
            p = _processes[job] = cli.start(command, f)
            while True:
                try:
                    return p.wait(timeout=config.CHECK_EVERY_S if resend else None), None
                except subprocess.TimeoutExpired:
                    seen, checked = kernel.idle_since(machine), time.time()
                if not seen or seen[0] != previous:  # it takes two checks in a row: idle, and with no new activity
                    previous = seen and seen[0]
                    continue
                os.killpg(p.pid, signal.SIGTERM)
                p.wait()
                break
        if _job(job)["state"] != "running":
            return 1, None
        # The VM's clock comes in whole seconds (up to 1 s off, always ahead) and the CLI needs more than 1 s to send anything,
        # so activity up to started + 1 belongs to an earlier job.
        activity, vm_now = seen
        arrived = activity - (vm_now - checked) > started + 1
        log.warning("job=%s machine=%s attempt=%d %s", job, machine, attempt + 1, "answer lost" if arrived else "code never arrived")
        if arrived:
            return 1, ("the connection to Colab dropped: the machine is idle, but the code may or may not have finished; "
                       "check before running it again")
    return 1, f"Colab did not receive the code in {config.RESENDS + 1} attempts.\nnext: `machine` with action=restart, then run it again"


def _kill(job: str, reason: str) -> None:
    with _db() as c:
        c.execute("UPDATE jobs SET state='interrupted', ended=?, note=? WHERE id=? AND state='running'", (time.time(), reason, job))
    p = _processes.get(job)
    if p is not None and p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    if event := _finished.get(job):
        event.wait(10)


def job_result(job: str, wait_s: float = 0, start: int | None = None) -> str:
    if not _JOB.fullmatch(job or ""):
        raise UserError("invalid job id; see `status`")
    if event := _finished.get(job):
        event.wait(max(0, min(wait_s, config.MAX_WAIT_S)))
    j = _job(job)
    if not j:
        raise UserError(f"job {job} not found; see `status`")
    text = _output(job)
    offset = max(0, len(text) - config.MAX_OUTPUT) if start is None else max(0, start)
    part = text[offset:offset + config.MAX_OUTPUT]
    head = f"job {job} · {j['kind']} on '{j['machine']}' · {j['state']} · {_duration((j['ended'] or time.time()) - j['started'])}"
    if j["state"] == "running":
        head += f"\nstill running.\nnext: `job_result` with job={job}"
    if j["note"]:
        head += "\n" + j["note"]
    if len(part) < len(text):
        head += f"\noutput truncated: characters {offset}–{offset + len(part)} of {len(text)}; use `start` to read another part"
    return head + ("\n\n" + part if part else "")


# --- machines -----------------------------------------------------------------

def start(name: str = "main", gpu: str | None = None, high_memory: bool = False, wait_s: float = 45) -> str:
    _check_name(name)
    gpu = gpu.upper() if gpu else None
    if gpu and gpu not in config.GPUS:  # the CLI silently turns an unknown GPU into an A100
        raise UserError(f"unknown GPU; use {', '.join(config.GPUS)}, or omit it for CPU")
    if name in names():
        raise UserError(f"machine '{name}' is already running; use it, or stop it first")
    command = [*config.CLI, "new", "-s", name, *(["--gpu", gpu] if gpu else []), *(["--high-mem"] if high_memory else [])]
    if gpu and gpu != "T4" and config.project():  # the ones the CLI's own request loses at 30 s
        command = [*config.CREATE, "create", name, gpu, *(["highmem"] if high_memory else [])]

    def when_done(job: str, rc: int) -> str:
        if rc:
            return _refusal(_output(job))
        _register(name, gpu or "CPU")
        return f"machine '{name}' started ({gpu or 'CPU'}); it stops by itself after {config.IDLE_MINUTES} idle minutes"

    return job_result(_new_job("start", name, lambda _: command, when_done), wait_s)


def _refusal(text: str) -> str:
    """Turns a failed start into what happened and what to do next."""
    another_gpu = ("not started: Colab refused a second machine. Accounts usually get one GPU at a time.\n"
                   "next: check `status`; use or stop the one listed there, or use action=attach if it is a [?] opened in the browser")
    if m := re.search(r"(?m)^reason=(\S+)$", text):  # from the Colab API
        if m[1] == "NO_RUNTIMES":
            return ("not started: Google has no free GPU of this type right now. Do not retry in a loop, it can get the account blocked.\n"
                    "next: try another GPU, or try again later")
        if m[1] == "TOO_MANY_ACTIVE_RUNTIMES":
            return another_gpu
        if m[1] in ("SERVICE_DISABLED", "USER_PROJECT_DENIED", "PERMISSION_DENIED"):
            return ("not started: the Colab API refused the project or the account.\n"
                    "next: ask the user to check that the API is enabled in the project and that the account is not blocked")
        return f"not started: the Colab API answered {m[1]}; details below"
    if "precondition failed" in text:
        return another_gpu
    if re.search(r"HTTP 50[234]", text):
        return ("not started: the Colab CLI's request was cut at about 30 s, a known problem with L4, G4 and A100.\n"
                "next: ask the user to set up the Colab API (`colab-agent project <id>`), or use gpu=T4 if 15 GB is enough. "
                "Check `status` first: the request may have left a [?] machine running, which costs compute units")
    return "not started; the reason is in the output below"


def attach(name: str = "browser", gpu: str | None = None) -> str:
    """Uses a VM opened elsewhere. The watchdog never stops it: it belongs to whoever opened it."""
    _check_name(name)
    with _lock:
        if name in names() or _busy(name):
            raise UserError(f"machine '{name}' already exists here; use it or pass another `name`")
        rc, text = cli.run(["attach", name, *([gpu] if gpu else [])], 45, config.ATTACH)
        if rc == 3:
            raise UserError(f"{text}\nnext: connect one in the browser, or pass `gpu` if there are several")
        if rc:
            raise UserError(f"could not attach: {text[-300:]}")
        found = text.splitlines()[-1]
        _register(name, found, external=True)
    return (f"using the browser's machine as '{name}' ({found}). It is a separate kernel: files and GPU memory are shared, variables are "
            "not.\nIt does not stop by itself from here; stop it only if the user asks")


def _stop(name: str) -> str:
    """Forgets the machine only once it is gone from Colab: a forgotten machine keeps costing money."""
    rc, text = cli.run(["stop", "-s", name], 60)
    if rc:
        rc, listing = cli.run(["sessions"], 60)
        if rc or re.search(rf"(?m)^\[{re.escape(name)}\] ", listing):
            _failed_stops.add(name)
            raise UserError(f"could not stop '{name}': {text[-300:]}\nnext: try again; it may still be using compute units")
    _unregister(name)
    _failed_stops.discard(name)
    return f"machine '{name}' stopped; everything in /content is gone"


def stop(name: str | None = None) -> str:
    name = _resolve(name)
    if job := _busy(name):
        _kill(job, "the machine was stopped")
    return _stop(name)


def restart(name: str | None = None) -> str:
    name = _resolve(name)
    if job := _busy(name):
        _kill(job, "the kernel was restarted")
    rc, text = cli.run(["restart-kernel", "-s", name], 60)
    touch(name)
    if rc:
        raise UserError(f"could not restart: {text[-400:]}")
    return f"kernel of '{name}' restarted: variables cleared, files kept"


def status() -> str:
    now = time.time()
    with _db() as c:
        machines = c.execute("SELECT * FROM machines ORDER BY created").fetchall()
        jobs = c.execute("SELECT * FROM jobs ORDER BY started DESC LIMIT 8").fetchall()
    rc, usage = cli.run(["usage"], 40)
    _, sessions = cli.run(["sessions"], 40)
    lines = ["# Account", usage if rc == 0 else f"Colab did not answer: {usage[-200:]}", "", "# Machines managed here"]
    for m in machines:
        if job := _busy(m["name"]):
            state = f"running job {job}"
        else:
            rule = "opened in the browser, never stopped from here" if m["external"] else f"stops after {config.IDLE_MINUTES} min"
            state = f"idle for {_duration(now - m['last_used'])} ({rule})"
        lines.append(f"- {m['name']} · {m['gpu']} · up for {_duration(now - m['created'])} · {state}")
    if not machines:
        lines.append("none")
    lines += ["", "# On Colab ([?] = opened elsewhere, e.g. in the browser; use it with `machine` action=attach)", sessions]
    if jobs:
        lines += ["", "# Recent jobs"] + [f"- {j['id']} · {j['kind']} · {j['machine']} · {j['state']} · "
                                          f"{_duration((j['ended'] or now) - j['started'])}" for j in jobs]
    return "\n".join(lines)


def _duration(s: float) -> str:
    return f"{s:.0f} s" if s < 90 else f"{s / 60:.0f} min" if s < 5400 else f"{s / 3600:.1f} h"


# --- running code ---------------------------------------------------------------

def run_code(code: str, machine: str | None = None, wait_s: float = 45, stop_when_done: bool = False) -> str:
    if not (code or "").strip():
        raise UserError("empty code")
    return job_result(submit(code, machine, stop_when_done=stop_when_done), wait_s)


def run_notebook(content: str, machine: str | None, when_done, wait_s: float, stop_when_done: bool) -> str:
    return job_result(submit(content, machine, "ipynb", when_done, stop_when_done), wait_s)


def submit(content: str, machine: str | None = None, extension: str = "py", when_done=None, stop_when_done: bool = False) -> str:
    """Starts a job and returns its id. `when_done(path)` gets the notebook with outputs and returns a note."""
    name = _resolve(machine)
    touch(name)

    def command(job: str) -> list[str]:
        path = config.JOBS / f"{job}.{extension}"
        path.write_text(content, encoding="utf-8")
        return [*config.CLI, "exec", "-s", name, "-f", str(path), "--timeout", "0", "--output-image", str(config.FILES / f"job-{job}.png")]

    def finish(job: str, rc: int) -> str | None:
        notes = []
        if (config.FILES / f"job-{job}.png").is_file():
            notes.append(f"last image saved as job-{job}.png in the exchange folder")
        steps = [lambda: when_done(config.JOBS / f"{job}_output.ipynb")] if when_done else []
        steps += [lambda: _stop(name)] if stop_when_done else []
        if _job(job)["state"] == "running":  # not interrupted
            for step in steps:
                try:
                    notes.append(step())
                except UserError as e:
                    notes.append(str(e))
        return "\n".join(notes) or None

    return _new_job("notebook" if extension == "ipynb" else "code", name, command, finish, resend=True)


def wait(job: str, seconds: float) -> tuple[str, str]:
    """For extensions: (state, note and output) of a job, waiting up to `seconds` for it to end."""
    if event := _finished.get(job):
        event.wait(seconds)
    j = _job(job)
    return j["state"], "\n".join(t for t in (j["note"], _output(job)) if t)


# --- files ----------------------------------------------------------------------

def _local(name: str) -> Path:
    if not name or name.startswith((".", "-")) or any(c in name for c in "/\\\0"):
        raise UserError("invalid file name: just the name, no folder")
    path = config.FILES / name
    if path.is_symlink():
        raise UserError("symbolic links are not allowed")
    return path


def _remote(path: str) -> str:
    if not path.startswith("/") or ".." in path.split("/") or "\0" in path:
        raise UserError("the path on the machine must be absolute, e.g. /content/data.csv")
    return path


def files(action: str, machine: str | None = None, path: str | None = None, name: str | None = None, text: str | None = None) -> str:
    if action == "folder":
        found = sorted((p for p in config.FILES.iterdir() if p.is_file() and p.name[0] != "."), key=lambda p: -p.stat().st_mtime)[:50]
        return "\n".join(f"- {p.name} · {p.stat().st_size / 1e6:.2f} MB" for p in found) or "the folder is empty"
    target = _resolve(machine)
    touch(target)
    if action == "list":
        return _ok(cli.run(["ls", "-s", target, _remote(path or "/content")], 45)) or "empty"
    if not path:
        raise UserError("missing `path` (on the machine, e.g. /content/data.csv)")
    return (_upload if action == "upload" else _download)(target, _remote(path), name, text)


def _upload(machine: str, remote: str, name: str | None, text: str | None) -> str:
    if (text is None) == (name is None):
        raise UserError("pass either `text` (content) or `name` (a file in the exchange folder)")
    source = _local(name) if text is None else config.JOBS / f"upload-{secrets.token_hex(4)}"
    try:
        if text is not None:
            source.write_text(text, encoding="utf-8")
        elif not source.is_file():
            raise UserError(f"'{name}' is not in the exchange folder; see action=folder")
        _ok(cli.run(["upload", "-s", machine, str(source), remote], 80))
    finally:
        if text is not None:
            source.unlink(missing_ok=True)
    return f"uploaded to {remote} on '{machine}'"


def _download(machine: str, remote: str, name: str | None, _: str | None) -> str:
    target = _local(name or remote.rsplit("/", 1)[-1])
    if target.exists():
        raise UserError(f"'{target.name}' already exists in the exchange folder; pass another `name`")
    _ok(cli.run(["download", "-s", machine, remote, str(target)], 80))
    if not target.is_file():
        raise UserError("Colab did not deliver the file")
    size, preview = target.stat().st_size, ""
    if size <= config.MAX_OUTPUT:
        try:
            preview = target.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            pass
    return f"saved as {target.name} ({size / 1e6:.2f} MB) in the exchange folder" + (f"\n\n{preview}" if preview else "")


def _ok(result: tuple[int, str]) -> str:
    rc, text = result
    if rc:
        raise UserError(text[-500:] or f"Colab returned error {rc}")
    return text


# --- watchdog -------------------------------------------------------------------

def sweep() -> list[str]:
    """Stops machines idle for IDLE_MINUTES. The ones opened in the browser are only forgotten."""
    stopped = []
    with _db() as c:
        idle = c.execute("SELECT name, external FROM machines WHERE last_used<?", (time.time() - config.IDLE_MINUTES * 60,)).fetchall()
    for name, external in idle:
        with _lock:
            if _busy(name):
                continue
            if external:
                cli.run(["forget", name], 30, config.ATTACH)
                _unregister(name)
                continue
            try:
                _stop(name)
                stopped.append(name)
                log.info("machine=%s stopped for being idle", name)
            except UserError:
                log.warning("machine=%s did not stop; will try again", name)
    return stopped


def _watch() -> None:
    while True:
        try:
            sweep()
        except Exception:
            log.exception("watchdog failed")
        time.sleep(60)
