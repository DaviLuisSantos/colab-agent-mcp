"""A fake Colab CLI: it keeps its machines in a JSON file and fails when a flag file asks it to."""
import stat
import sys

import pytest

FAKE = '''#!%s
import json, os, subprocess, sys
ROOT = %r
def f(n): return os.path.join(ROOT, n)
S = json.load(open(f("sessions.json"))) if os.path.exists(f("sessions.json")) else {}
def save(): json.dump(S, open(f("sessions.json"), "w"))
def say(text, rc=0): print(text); sys.exit(rc)
a = sys.argv[1:]; cmd = a[0]
open(f("calls"), "a").write(json.dumps(a) + "\\n"); json.dump(dict(os.environ), open(f("env"), "w"))
name = a[a.index("-s") + 1] if "-s" in a else None
if cmd == "attach":
    if not os.path.exists(f("browser")): say("open now: none", 3)
    S[a[1]] = {}; save(); print("A100")
elif cmd == "forget": S.pop(a[1], None); save()
elif cmd == "create":
    if a[2] == "A100": say("reason=NO_RUNTIMES\\nno capacity", 4)
    S[a[1]] = {}; save(); print("VM ready.")
elif cmd == "new":
    if "G4" in a: say("[colab] Allocation refused (precondition failed).", 1)
    if "L4" in a: say("[colab] Backend returned HTTP 503 while allocating", 1)
    S[name] = {}; save(); print("[colab] Session READY.")
elif cmd == "sessions":
    print("\\n".join("[%%s] ep | Hardware: T4" %% n for n in S) or "[colab] No active sessions found on server.")
elif cmd == "usage": print("Current balance: 100.00 compute units")
elif cmd == "stop":
    if os.path.exists(f("stop_fails")): say("network error", 1)
    if name not in S: say("[colab] Session not found.", 1)
    del S[name]; save()
elif cmd == "exec":
    path = a[a.index("-f") + 1]
    if path.endswith(".ipynb"):
        nb = json.load(open(path))
        for c in nb["cells"]:
            if c["cell_type"] == "code": c["outputs"] = [{"output_type": "stream", "name": "stdout", "text": "done"}]
        json.dump(nb, open(path[:-6] + "_output.ipynb", "w"))
    else: sys.exit(subprocess.run([sys.executable, "-I", path]).returncode)
elif cmd == "upload": open(f("uploaded"), "wb").write(open(a[-2], "rb").read())
elif cmd == "download": open(a[-1], "w").write("remote content")
elif cmd == "ls": print("sample_data/")
'''


@pytest.fixture
def colab(tmp_path, monkeypatch):
    from colab_agent_mcp import config, machines
    fake, state = tmp_path / "fake", tmp_path / "state"
    fake.mkdir()
    state.mkdir()
    exe = fake / "colab"
    exe.write_text(FAKE % (sys.executable, str(fake)))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    for name, value in {"STATE": state, "CREDENTIALS": state / "credentials", "HOME": state / "home", "JOBS": state / "jobs",
                        "BACKUPS": state / "backups", "DB": state / "db.sqlite", "FILES": tmp_path / "files",
                        "CLI": (str(exe),), "ATTACH": (str(exe),), "CREATE": (str(exe),)}.items():
        monkeypatch.setattr(config, name, value)
    config.FILES.mkdir()
    monkeypatch.setenv("COLAB_MCP_TOKEN", "server-secret-" + "x" * 20)
    for registry in (machines._finished, machines._processes, machines._failed_stops):
        registry.clear()
    machines.start_service(watch=False)
    return fake
