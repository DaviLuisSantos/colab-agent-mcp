"""Creates a VM through Colab's public API (colaboratory.googleapis.com) instead of the CLI's blocking request.

The CLI (0.8.1) waits on a single POST that Google cuts at about 30 s, which is not enough for L4, G4 and A100. Here creation is an
operation that is polled until it ends. Only creation goes this way: the VM is then registered in the CLI like any other.

Runs inside the CLI's virtualenv: `create <name> <GPU> [highmem]` or `check`. The project comes in COLAB_MCP_PROJECT.
Exit codes: 0 = ok, 4 = refused (the `reason=` line says why), 5 = project or permission problem.
"""
import os
import re
import signal
import sys
import time
import uuid

BASE = "https://colaboratory.googleapis.com"
LIMIT_S = 8 * 60


class Refused(Exception):
    def __init__(self, reason: str, text: str, rc: int = 4):
        super().__init__(text)
        self.reason, self.rc = reason, rc


def _reason(error: dict) -> str:
    return next((d["reason"] for d in error.get("details", []) if d.get("reason")), str(error.get("status") or error.get("code") or "?"))


def _call(session, method: str, path: str, **kw) -> dict:
    r = session.request(method, BASE + path, headers={"X-Goog-User-Project": os.environ.get("COLAB_MCP_PROJECT", "")}, timeout=60, **kw)
    try:
        body = r.json() if r.text.strip() else {}
    except ValueError:
        body = {}
    if r.status_code >= 400:
        error = body.get("error") or {}
        raise Refused(_reason(error) if error else f"HTTP_{r.status_code}", error.get("message", f"HTTP {r.status_code}")[:400],
                      5 if r.status_code in (401, 403) else 4)
    return body


def _eligible(session) -> list[dict]:
    return [s["key"] for s in _call(session, "GET", "/v1beta/runtimespecs").get("runtimeSpecs", []) if s.get("eligible")]


def _spec(session, gpu: str, high_memory: bool) -> dict:
    specs = [s for s in _eligible(session) if s.get("accelerator") == gpu]
    if not specs:
        raise Refused("NOT_ELIGIBLE", f"Google does not list {gpu} as available to this account")
    wanted = "SHAPE_HIGHMEM" if high_memory else "SHAPE_STANDARD"
    return next((s for s in specs if s.get("shape") == wanted), specs[0])  # L4 and G4 come in a single shape


def create(session, register, gpu: str, high_memory: bool) -> None:
    """`register(url)` adds the VM with that address to the CLI."""
    spec = _spec(session, gpu, high_memory)
    runtime_id = f"r-{uuid.uuid4()}"
    done = False
    try:
        # Exactly one creation request, never a loop: retries have got paid accounts blocked.
        op = _call(session, "POST", "/v1beta/runtimes", params={"runtimeId": runtime_id, "requestId": str(uuid.uuid4())},
                   json={"runtimeSpec": spec})
        deadline, failures = time.monotonic() + LIMIT_S, 0
        while not op.get("done"):
            if time.monotonic() > deadline:
                raise Refused("TIMED_OUT", f"Colab did not finish starting the VM within {LIMIT_S // 60} min")
            try:
                op = _call(session, "GET", f"/v1beta/{op['name']}:wait", params={"timeout": "30s"})
                failures = 0
            except (Refused, OSError) as e:  # polling again creates nothing
                failures += 1
                if failures >= 5 or getattr(e, "rc", 0) == 5:
                    raise
                time.sleep(5)
        if error := op.get("error"):
            raise Refused(_reason(error), error.get("message", "")[:400])
        register(op["response"]["connectionInfo"]["url"])
        done = True
    finally:
        if not done:  # never leave a paid VM that nobody is tracking
            try:
                _call(session, "DELETE", f"/v1beta/runtimes/{runtime_id}", params={"allowMissing": "true"})
            except Exception as e:
                print(f"WARNING: could not confirm the cleanup ({type(e).__name__}); look for a leftover [?] VM in `status`")


def main(args: list[str]) -> int:
    from colab_cli.common import state
    from colab_cli.state import SessionState
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that the cleanup runs

    def register(url: str) -> None:
        for attempt in range(4):
            for a in state.client.list_assignments():
                p = a.runtime_proxy_info
                if p.url.rstrip("/") == url.rstrip("/"):
                    state.store.add(SessionState(name=args[1], token=p.token, url=p.url, endpoint=a.endpoint, token_expires_at=p.expires_at(),
                                                 variant=a.variant.name, accelerator=a.accelerator.value, machine_shape=a.machine_shape.name))
                    return
            time.sleep(2 * attempt + 1)
        raise Refused("NOT_LISTED", "the VM started but never showed up in Colab's list, so its deletion was requested")

    try:
        if args[0] == "check":
            gpus = sorted({s["accelerator"] for s in _eligible(state.client.session)} - {"NONE"})
            print("Colab API ok. Accelerators available to this account: " + ", ".join(gpus))
        else:
            create(state.client.session, register, args[2], "highmem" in args[3:])
            print("VM ready.")
        return 0
    except Refused as e:
        print(f"reason={e.reason}\n{re.sub(r'ya29[^ ]+', '...', str(e))}")
        return e.rc


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
