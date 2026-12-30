"""Asks the VM's Jupyter whether a job's code is really running.

`colab exec` sometimes sends code that the VM never receives, and then waits forever. The state shown by the CLI is its own
bookkeeping and cannot reveal that.
"""
import json
import urllib.request
from datetime import datetime
from email.utils import parsedate_to_datetime

from . import config


def idle_since(machine: str) -> tuple[float, float] | None:
    """(last activity, current time), both on the VM's clock, if the kernel is idle. None if busy or unknown."""
    try:
        s = json.loads((config.HOME / ".config/colab-cli/sessions.json").read_text())[machine]
        if not s["kernel_id"] or not s["url"].startswith("https://"):
            return None
        request = urllib.request.Request(f"{s['url'].rstrip('/')}/api/kernels/{s['kernel_id']}", headers={
            "X-Colab-Runtime-Proxy-Token": s["token"], "X-Colab-Client-Agent": "colab-cli"})
        with urllib.request.urlopen(request, timeout=20) as r:
            kernel, now = json.load(r), parsedate_to_datetime(r.headers["Date"]).timestamp()
        if kernel["execution_state"] != "idle":
            return None
        return datetime.fromisoformat(kernel["last_activity"]).timestamp(), now
    except (OSError, ValueError, KeyError, TypeError):
        return None
