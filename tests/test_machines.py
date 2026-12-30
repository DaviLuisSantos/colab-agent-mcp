import json
import re
import time

import pytest

from colab_agent_mcp import config, machines as m
from colab_agent_mcp.config import UserError


def job_id(text):
    return re.search(r"job ([0-9a-f]{8})", text).group(1)


def running(colab):
    return list(json.loads((colab / "sessions.json").read_text()))


def calls(colab):
    return (colab / "calls").read_text()


def make_idle():
    with m._db() as c:
        c.execute("UPDATE machines SET last_used=?", (time.time() - config.IDLE_MINUTES * 60 - 5,))


def test_start_run_stop(colab):
    assert "started (T4)" in m.start(gpu="t4")
    r = m.run_code("print(6*7)")
    assert "· ok ·" in r and r.endswith("42")
    assert "stopped" in m.stop() and running(colab) == []
    with pytest.raises(UserError, match="no machine"):
        m.run_code("1")


def test_code_errors_are_shown(colab):
    m.start()
    r = m.run_code("raise ValueError('broken')")
    assert "· error ·" in r and "ValueError: broken" in r


def test_refused_gpu_is_not_registered_and_says_what_to_do(colab):
    r = m.start("a", "L4")
    assert "· error ·" in r and "30 s" in r and "colab-agent project" in r
    assert "one GPU at a time" in m.start("b", "G4")
    assert m.names() == []
    with pytest.raises(UserError, match="unknown GPU"):
        m.start(gpu="RTX9")


def test_api_is_used_only_for_the_gpus_that_need_it(colab):
    (config.STATE / "project").write_text("my-project\n")
    assert "started (L4)" in m.start("a", "L4") and '["create", "a", "L4"]' in calls(colab)
    assert json.loads((colab / "env").read_text())["COLAB_MCP_PROJECT"] == "my-project"
    assert "no free GPU" in m.start("b", "A100")
    m.start("c", "T4")
    assert '["new", "-s", "c", "--gpu", "T4"]' in calls(colab)


def test_cli_gets_no_server_secret_and_never_retries_creation(colab):
    m.start()
    env = json.loads((colab / "env").read_text())
    assert "server-secret" not in str(env) and env["COLAB_CLI_ASSIGN_RETRIES"] == "0"


def test_long_job_returns_an_id_and_keeps_the_machine_busy(colab):
    m.start()
    r = m.run_code("import time; print('a', flush=True); time.sleep(1.5); print('b')", wait_s=0)
    assert "still running" in r
    with pytest.raises(UserError, match="busy"):
        m.run_code("1")
    make_idle()
    assert m.sweep() == []  # busy is not idle
    assert "b" in m.job_result(job_id(r), 10)


def test_watchdog_stops_only_the_idle_machine(colab):
    m.start("old")
    make_idle()
    m.start("new")
    assert m.sweep() == ["old"] and running(colab) == ["new"]


def test_failed_stop_does_not_forget_the_machine(colab):
    m.start()
    (colab / "stop_fails").touch()
    make_idle()
    assert m.sweep() == [] and m._failed_stops == {"main"} and m.names() == ["main"]
    (colab / "stop_fails").unlink()
    assert m.sweep() == ["main"] and not m._failed_stops


def test_machine_already_gone_from_colab_leaves_the_list(colab):
    m.start()
    (colab / "sessions.json").write_text("{}")
    assert "stopped" in m.stop() and m.names() == []


def test_stop_interrupts_the_job(colab):
    m.start()
    job = job_id(m.run_code("import time; time.sleep(60)", wait_s=0))
    time.sleep(0.3)
    m.stop()
    assert "interrupted" in m.job_result(job)


def test_stop_when_done(colab):
    m.start()
    assert "stopped" in m.run_code("print(1)", stop_when_done=True)
    assert running(colab) == []


def test_server_restart_keeps_a_starting_machine_under_the_watchdog(colab):
    with m._db() as c:
        c.execute("INSERT INTO jobs VALUES ('aaaaaaaa','start','x','running',NULL,?,NULL,NULL)", (time.time(),))
    m.start_service(watch=False)
    assert "interrupted" in m.job_result("aaaaaaaa") and m.names() == ["x"]


def test_long_output_is_paged(colab):
    m.start()
    r = m.run_code("print('x'*30000 + 'END')")
    assert r.endswith("END") and "output truncated" in r and len(r) < 13_000
    assert m.job_result(job_id(r), start=0).count("x") >= 11_990


@pytest.mark.parametrize("name", ["colab", "../x", "-s", "a b", "", "a;b"])
def test_bad_names(colab, name):
    with pytest.raises(UserError):
        m.start(name)


def test_files(colab):
    m.start()
    m.files("upload", path="/content/a.txt", text="olá")
    assert (colab / "uploaded").read_text() == "olá" and not list(config.JOBS.glob("upload-*"))
    r = m.files("download", path="/content/r.txt")
    assert "remote content" in r and "r.txt" in m.files("folder")
    with pytest.raises(UserError, match="already exists"):
        m.files("download", path="/content/r.txt")
    for kw in ({"path": "/content/a", "name": "../../state/x"}, {"path": "/content/a", "name": ".env"},
               {"path": "relative.txt", "text": "x"}, {"path": "/content/../etc/x", "text": "x"}):
        with pytest.raises(UserError):
            m.files("upload", **kw)


def test_browser_machine_is_used_but_never_stopped_by_the_watchdog(colab):
    with pytest.raises(UserError, match="none"):
        m.attach()
    (colab / "browser").touch()
    assert "A100" in m.attach()
    with pytest.raises(UserError, match="already exists"):
        m.attach()
    assert "hi" in m.run_code("print('hi')")
    assert "never stopped from here" in m.status()
    make_idle()
    assert m.sweep() == [] and m.names() == [] and '"stop"' not in calls(colab)


def idle_kernel(monkeypatch, activity):
    """An idle kernel whose last activity is `activity(now)`."""
    now = time.time()
    monkeypatch.setattr(config, "CHECK_EVERY_S", 0.3)
    monkeypatch.setattr(m.kernel, "idle_since", lambda _: (activity(now), float(int(time.time()))))


def test_code_that_never_arrived_is_sent_again(colab, monkeypatch):
    m.start()
    idle_kernel(monkeypatch, lambda now: now - 0.1)
    flag = str(colab / "flag")
    r = m.run_code(f"import os, time\nif not os.path.exists({flag!r}):\n    open({flag!r}, 'w'); time.sleep(60)\nprint('arrived')")
    assert "· ok ·" in r and "arrived" in r


def test_lost_answer_does_not_run_the_code_twice(colab, monkeypatch):
    m.start()
    idle_kernel(monkeypatch, lambda now: now + 5)
    r = m.run_code("import time; time.sleep(60)")
    assert "· error ·" in r and "check before" in r and calls(colab).count('"exec"') == 1


def test_gives_up_after_the_resends(colab, monkeypatch):
    m.start()
    idle_kernel(monkeypatch, lambda now: now - 0.1)
    assert "did not receive" in m.run_code("import time; time.sleep(60)")
    assert calls(colab).count('"exec"') == config.RESENDS + 1


def test_unknown_kernel_state_lets_the_job_go_on(colab, monkeypatch):
    m.start()
    monkeypatch.setattr(config, "CHECK_EVERY_S", 0.2)
    assert "done" in m.run_code("import time; time.sleep(1); print('done')")
