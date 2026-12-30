"""Read, edit, create and run Drive notebooks. Cells are counted from 1."""
import json
import secrets

from . import config, drive, machines
from .config import UserError

_TYPES = {"code": "code", "text": "markdown"}
_PAGE = 30_000


def _parse(raw: bytes) -> dict:
    try:
        nb = json.loads(raw)
    except ValueError:
        nb = None
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        raise UserError("the file is not a valid notebook (format 4)")
    return nb


def _dump(nb: dict) -> bytes:
    return json.dumps(nb, ensure_ascii=False, indent=2).encode("utf-8")


def _source(cell: dict) -> str:
    s = cell.get("source", "")
    return "".join(s) if isinstance(s, list) else s


def _cell(kind: str, text: str) -> dict:
    c = {"cell_type": _TYPES[kind], "metadata": {"id": secrets.token_urlsafe(9)}, "source": text.splitlines(keepends=True)}
    return c | {"execution_count": None, "outputs": []} if kind == "code" else c


def _output(cell: dict) -> str:
    parts = []
    for o in cell.get("outputs", []):
        t = o.get("text") or (o.get("data") or {}).get("text/plain") or ""
        if o.get("output_type") == "error":
            t = f"{o.get('ename')}: {o.get('evalue')}"
        parts.append("".join(t) if isinstance(t, list) else str(t))
        if any(k.startswith("image/") for k in o.get("data") or {}):
            parts.append("[image]")
    return "\n".join(p for p in parts if p).strip()


def _link(id_: str) -> str:
    return f"https://colab.research.google.com/drive/{id_}"


def search(query: str | None = None, limit: int = 20) -> str:
    found = drive.search((query or "").strip() or None, limit)
    return "\n".join(f"- {f['name']} · {f.get('modifiedTime', '')[:10]} · id {f['id']}" for f in found) or "no notebooks"


def read(notebook: str, first: int = 1, last: int | None = None, outputs: bool = False) -> str:
    m = drive.metadata(notebook)
    cells = _parse(drive.download(m))["cells"]
    lines = [f"# {m['name']} · {len(cells)} cells · revision {m.get('headRevisionId')}", _link(m["id"])]
    size = 0
    for i, c in enumerate(cells[:last], 1):
        if i < first:
            continue
        block = f"\n--- {i} [{'code' if c.get('cell_type') == 'code' else 'text'}]\n{_source(c)}"
        if outputs and (out := _output(c)):
            block += f"\n>>> output\n{out[:2000]}" + (" […]" if len(out) > 2000 else "")
        if size and size + len(block) > _PAGE:
            lines.append(f"\ncells from {i} on are missing; read them with first={i}")
            break
        if len(block) > _PAGE:
            block = block[:_PAGE] + "\n[cell truncated]"
        size += len(block)
        lines.append(block)
    return "\n".join(lines)


def apply(cells: list[dict], changes: list[dict]) -> tuple[list[dict], list[str]]:
    """Every position refers to the notebook as it was read, even with several changes at once."""
    inserted: dict[int, list[dict]] = {}
    changed: dict[int, dict | None] = {}
    summary = []
    for change in changes:
        action, n, text = change.get("action"), change.get("cell"), change.get("text")
        end = len(cells) + (1 if action == "insert" else 0)
        if action == "insert" and n is None:
            n = end
        if action not in ("replace", "insert", "delete"):
            raise UserError("action must be replace, insert or delete")
        if not isinstance(n, int) or not 1 <= n <= end:
            raise UserError(f"cell {n} does not exist (1 to {end})")
        if action != "delete" and not isinstance(text, str):
            raise UserError(f"missing `text` in {action} {n}")
        if action == "insert":
            kind = change.get("type") or "code"
            if kind not in _TYPES:
                raise UserError("type must be code or text")
            inserted.setdefault(n, []).append(_cell(kind, text))
            summary.append(f"+ new cell before {n} [{kind}]\n{text[:600]}")
            continue
        if n in changed:
            raise UserError(f"two changes to the same cell ({n})")
        old = cells[n - 1]
        if action == "delete":
            changed[n] = None
            summary.append(f"- delete {n}\n{_source(old)[:600]}")
        else:
            changed[n] = {**old, "source": text.splitlines(keepends=True)}
            if old.get("cell_type") == "code":
                changed[n] |= {"outputs": [], "execution_count": None}
            summary.append(f"~ replace {n}\nfrom:\n{_source(old)[:600]}\nto:\n{text[:600]}")
    result = []
    for i in range(1, len(cells) + 2):
        result += inserted.get(i, [])
        if i <= len(cells) and (c := changed.get(i, cells[i - 1])) is not None:
            result.append(c)
    return result, summary


def edit(notebook: str, changes: list[dict], revision: str | None = None, save: bool = False) -> str:
    if not changes:
        raise UserError("no changes")
    m = drive.metadata(notebook)
    if save and not revision:
        raise UserError("to save, pass the `revision` shown by `read_notebook`")
    if revision and revision != m.get("headRevisionId"):
        raise UserError("the notebook changed after you read it; nothing was saved.\nnext: `read_notebook` again")
    raw = drive.download(m)
    nb = _parse(raw)
    nb["cells"], summary = apply(nb["cells"], changes)
    if not save:
        return "PREVIEW (nothing saved; use save=true)\n\n" + "\n\n".join(summary)
    new = drive.save(m, raw, _dump(nb))
    return (f"saved: {m['name']} · {len(nb['cells'])} cells · revision {new.get('headRevisionId')}\n{_link(m['id'])}\n"
            "If it is open in a browser, reload that tab before editing there.")


def create(name: str, cells: list[dict], save: bool = False) -> str:
    name = (name or "").strip()
    if not name or "/" in name:
        raise UserError("invalid name")
    name = name if name.lower().endswith(".ipynb") else f"{name}.ipynb"
    new, _ = apply([], [{**c, "action": "insert", "cell": 1} for c in cells])
    if not save:
        return f"PREVIEW: would create {name} with {len(new)} cells in the root of Drive (use save=true)"
    m = drive.create(name, _dump({"nbformat": 4, "nbformat_minor": 0, "cells": new, "metadata": {
        "colab": {"provenance": []}, "kernelspec": {"name": "python3", "display_name": "Python 3"}, "language_info": {"name": "python"}}}))
    return f"created: {m['name']} · id {m['id']} · revision {m.get('headRevisionId')}\n{_link(m['id'])}"


def run(notebook: str, machine: str | None = None, save_outputs: bool = False, wait_s: int = 45, stop_when_done: bool = False) -> str:
    m = drive.metadata(notebook)
    raw = drive.download(m)
    original = _parse(raw)
    if save_outputs and not m.get("capabilities", {}).get("canEdit"):
        raise UserError("this account can only read this notebook; use save_outputs=false")

    def store(path) -> str:
        """Copies only the outputs into the original, because the CLI rewrites the whole file."""
        if not path.is_file():
            return "there is no output notebook"
        done = _parse(path.read_bytes())["cells"]
        if len(done) != len(original["cells"]):
            return "the output notebook does not match the original; nothing was saved to Drive"
        for old, new in zip(original["cells"], done):
            if old.get("cell_type") == "code":
                old["outputs"] = new.get("outputs", [])
        saved = drive.save(m, raw, _dump(original))
        return f"outputs saved to {m['name']} · revision {saved.get('headRevisionId')}"

    return machines.run_notebook(raw.decode("utf-8"), machine, store if save_outputs else None, wait_s, stop_when_done)
