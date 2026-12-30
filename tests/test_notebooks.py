import json

import pytest

from colab_agent_mcp import config, drive, machines, notebooks as n
from colab_agent_mcp.config import UserError

ID = "notebook-id-for-tests"


def notebook(*sources):
    return {"nbformat": 4, "nbformat_minor": 0, "metadata": {"extra": "kept"}, "cells": [
        {"cell_type": "code", "metadata": {}, "source": [s], "outputs": [{"output_type": "stream", "text": ["old"]}],
         "execution_count": 3} for s in sources]}


class Response:
    def __init__(self, body=None, content=b""):
        self.status_code, self._body, self.content = 200, body, content

    def json(self):
        return self._body


class FakeDrive:
    def __init__(self):
        self.revision, self.content = 1, json.dumps(notebook("one", "two", "three")).encode()
        self.meta = {"name": "a.ipynb", "mimeType": drive.MIME, "capabilities": {"canEdit": True}}
        self.calls, self.on_metadata = [], None

    def _metadata(self):
        return {"id": ID, "headRevisionId": f"r{self.revision}", **self.meta}

    def request(self, method, url, timeout=None, params=None, headers=None, data=None):
        self.calls.append((method, url, params))
        if method == "PATCH":
            self.content, self.revision = data, self.revision + 1
        elif method == "POST":
            self.created = data
        elif (params or {}).get("alt") == "media":
            return Response(content=self.content)
        elif url.endswith("/files"):
            return Response({"files": [self._metadata(), {"id": "x", "name": "photo.png", "mimeType": "image/png"}]})
        r = Response(self._metadata())
        if method == "GET" and self.on_metadata:
            self.on_metadata()
        return r

    @property
    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture
def d(colab, monkeypatch):
    fake = FakeDrive()
    monkeypatch.setattr(drive, "_client", lambda: fake)
    return fake


def test_read_shows_the_revision_and_the_requested_cells(d):
    r = n.read(f"https://colab.research.google.com/drive/{ID}?usp=sharing#scrollTo=x", first=2, last=2, outputs=True)
    assert "revision r1" in r and "two" in r and "one" not in r.split("---", 1)[1] and "old" in r


def test_edit_uses_the_positions_of_the_original(d):
    changes = [{"action": "delete", "cell": 1}, {"action": "replace", "cell": 3, "text": "THREE"},
               {"action": "insert", "cell": 2, "text": "before", "type": "text"}, {"action": "insert", "text": "last"}]
    assert "PREVIEW" in n.edit(ID, changes) and not d.writes
    before = d.content
    assert "revision r2" in n.edit(ID, changes, "r1", save=True)
    new = json.loads(d.content)
    assert ["".join(c["source"]) for c in new["cells"]] == ["before", "two", "THREE", "last"]
    assert new["cells"][2]["outputs"] == [] and new["cells"][1]["outputs"] and new["metadata"] == {"extra": "kept"}
    backup, = (config.BACKUPS / ID).iterdir()
    assert backup.read_bytes() == before


def test_does_not_save_over_someone_elses_change(d):
    changes = [{"action": "delete", "cell": 1}]
    for revision in (None, "r0"):
        with pytest.raises(UserError, match="revision|changed"):
            n.edit(ID, changes, revision, save=True)
    reads = []

    def someone_edits():  # between our read and our save
        reads.append(1)
        if len(reads) == 1:
            d.revision += 1
    d.on_metadata = someone_edits
    with pytest.raises(UserError, match="changed on Drive"):
        n.edit(ID, changes, "r1", save=True)
    assert not d.writes


def test_only_notebooks(d):
    d.meta["name"], d.meta["mimeType"] = "contract.pdf", "application/pdf"
    for attempt in (lambda: n.read(ID), lambda: n.edit(ID, [{"action": "delete", "cell": 1}], "r1", True)):
        with pytest.raises(UserError, match="only .ipynb"):
            attempt()
    assert not d.writes


def test_read_only_and_invalid_changes(d):
    d.meta["capabilities"] = {"canEdit": False}
    with pytest.raises(UserError, match="only read"):
        n.edit(ID, [{"action": "delete", "cell": 1}], "r1", True)
    for bad in ({"action": "delete", "cell": 9}, {"action": "x", "cell": 1}, {"action": "replace", "cell": 1}, {"action": "delete"}):
        with pytest.raises(UserError):
            n.edit(ID, [bad])
    with pytest.raises(UserError, match="invalid"):
        n.read("../../about")


def test_search_escapes_quotes_and_returns_only_notebooks(d):
    r = n.search("it's")
    assert "a.ipynb" in r and "photo.png" not in r and "it\\'s" in d.calls[-1][2]["q"]


def test_create(d):
    assert "PREVIEW" in n.create("new", [{"text": "a"}]) and not d.writes
    assert "created" in n.create("new", [{"text": "# t", "type": "text"}, {"text": "a"}], save=True)
    assert b'"new.ipynb"' in d.created and d.created.index(b"# t") < d.created.index(b'"a"')


def test_run_saves_only_the_outputs(d):
    machines.start()
    n.run(ID)
    assert not d.writes
    assert "outputs saved" in n.run(ID, save_outputs=True)
    cell = json.loads(d.content)["cells"][0]
    assert cell["outputs"][0]["text"] == "done" and cell["source"] == ["one"]
    assert len(list((config.BACKUPS / ID).iterdir())) == 1


def test_without_authorization(colab):
    with pytest.raises(UserError, match="colab-agent drive"):
        n.search()
