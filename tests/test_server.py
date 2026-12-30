import asyncio

import pytest
from fastmcp import Client

from colab_agent_mcp import cli, config, server


def test_tools_are_documented_and_errors_reach_the_agent(colab):
    async def go():
        async with Client(server.mcp) as c:
            return await c.list_tools(), await c.call_tool("run_code", {"code": "1"}, raise_on_error=False)
    tools, r = asyncio.run(go())
    assert {t.name for t in tools} == {"status", "machine", "run_code", "job_result", "files", "list_notebooks", "read_notebook",
                                       "edit_notebook", "create_notebook", "run_notebook"}
    assert all(t.description and t.annotations for t in tools)
    assert r.is_error and "no machine is running" in r.content[0].text


def test_requires_a_real_token(monkeypatch):
    monkeypatch.setenv("COLAB_MCP_TOKEN", "short")
    with pytest.raises(SystemExit):
        server.token_auth()


def test_extensions_start_with_the_server(colab, monkeypatch, tmp_path):
    (tmp_path / "extension_for_test.py").write_text("started = []\ndef start(): started.append(1)\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(config, "EXTENSIONS", ("extension_for_test",))
    monkeypatch.setattr(server.machines, "start_service", lambda: None)
    monkeypatch.setattr(server.mcp, "run", lambda **_: None)
    server.main()
    import extension_for_test
    assert extension_for_test.started == [1]


def test_clean_output():
    assert cli.clean("\x1b[31mx\x1b[0m\n10%\r50%\r100%\r\n\x1b_Gf=100;AAAA\x1b\\end") == "x\n100%\nend"
