"""Registers in the CLI a VM that was opened elsewhere, such as in the browser. The CLI has no command for this yet.

Runs inside the CLI's virtualenv: `attach <name> [GPU]` or `forget <name>` (which leaves the VM running).
"""
import sys

from colab_cli.common import state
from colab_cli.state import SessionState


def attach(name: str, gpu: str | None) -> int:
    known = {s.endpoint for s in state.store.list().values()}
    others = [a for a in state.client.list_assignments() if a.endpoint not in known]
    found = [a for a in others if not gpu or a.accelerator.value == gpu]
    if len(found) != 1:
        print(f"need exactly one VM opened elsewhere{f' with {gpu}' if gpu else ''}; "
              f"open now: {', '.join(a.accelerator.value for a in others) or 'none'}")
        return 3
    a = found[0]
    p = a.runtime_proxy_info
    state.store.add(SessionState(name=name, token=p.token, url=p.url, endpoint=a.endpoint, token_expires_at=p.expires_at(),
                                 variant=a.variant.name, accelerator=a.accelerator.value, machine_shape=a.machine_shape.name))
    print(a.accelerator.value if a.accelerator.value != "NONE" else "CPU")
    return 0


if __name__ == "__main__":
    action, name, *rest = sys.argv[1:]
    if action == "forget":
        state.store.remove(name)
    else:
        raise SystemExit(attach(name, rest[0] if rest else None))
