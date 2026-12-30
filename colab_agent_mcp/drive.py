"""Google Drive access restricted to .ipynb files: always keeps a copy before saving, never deletes."""
import json
import os
import re
import threading
import time

from google.auth.exceptions import GoogleAuthError, RefreshError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials

from . import config
from .config import UserError

SCOPES = ["https://www.googleapis.com/auth/drive"]
API = "https://www.googleapis.com/drive/v3/"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/"
MIME = "application/vnd.google.colaboratory"
FIELDS = "id,name,mimeType,modifiedTime,size,headRevisionId,trashed,capabilities/canEdit"
_ID = re.compile(r"[A-Za-z0-9_-]{15,100}")
_URL = re.compile(r"(?:/drive/|/file/d/|[?&]id=|fileId=)([A-Za-z0-9_-]{15,100})")
_lock = threading.Lock()
_session = None


def token_path():
    return config.CREDENTIALS / "drive-token.json"


def authorized() -> bool:
    return token_path().is_file()


def save_token(creds: Credentials) -> None:
    config.CREDENTIALS.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = token_path().with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(creds.to_json())
    os.replace(tmp, token_path())


def _client():
    global _session
    if not authorized():
        raise UserError("Drive notebooks are not authorized yet.\nnext: ask the user to run `colab-agent drive` on the server")
    stamp = token_path().stat().st_mtime
    with _lock:
        if _session is None or _session[0] != stamp:
            _session = (stamp, AuthorizedSession(Credentials.from_authorized_user_file(str(token_path()), SCOPES)))
        return _session[1]


def _call(method: str, url: str, **kw):
    try:
        r = _client().request(method, url, timeout=60, **kw)
    except RefreshError:
        raise UserError("the Drive authorization expired or was revoked.\n"
                        "next: ask the user to run `colab-agent drive` on the server") from None
    except (GoogleAuthError, OSError) as e:  # requests' exceptions are OSErrors
        raise UserError(f"Google Drive did not answer ({type(e).__name__})") from None
    if r.status_code == 404:
        raise UserError("notebook not found in this account")
    if r.status_code >= 400:
        try:
            message = r.json()["error"]["message"]
        except Exception:
            message = "no details"
        raise UserError(f"Google Drive refused ({r.status_code}): {message[:300]}")
    return r


def id_from(ref: str) -> str:
    ref = (ref or "").strip()
    if m := _URL.search(ref):
        return m.group(1)
    if _ID.fullmatch(ref):
        return ref
    raise UserError("invalid notebook: pass the id from `list_notebooks` or the Colab URL")


def _is_notebook(m: dict) -> bool:
    return m.get("mimeType") == MIME or m.get("name", "").lower().endswith(".ipynb")


def metadata(ref: str) -> dict:
    m = _call("GET", f"{API}files/{id_from(ref)}", params={"fields": FIELDS, "supportsAllDrives": "true"}).json()
    if not _is_notebook(m):
        raise UserError("this file is not a notebook; only .ipynb files are allowed")
    if m.get("trashed"):
        raise UserError("this notebook is in the trash")
    if int(m.get("size") or 0) > config.MAX_NOTEBOOK:
        raise UserError("notebook too large (over 50 MB); clear its outputs in Colab")
    return m


def search(query: str | None, limit: int) -> list[dict]:
    q = f"trashed=false and (mimeType='{MIME}' or name contains '.ipynb')"
    if query:
        safe = query.replace("\\", "\\\\").replace("'", "\\'")
        q += f" and (name contains '{safe}' or fullText contains '{safe}')"
    params = {"q": q, "pageSize": max(1, min(limit, 100)), "fields": f"files({FIELDS})"}
    if not query:  # Drive cannot sort full-text queries
        params["orderBy"] = "modifiedTime desc"
    found = [f for f in _call("GET", f"{API}files", params=params).json().get("files", []) if _is_notebook(f)]
    return sorted(found, key=lambda f: f.get("modifiedTime", ""), reverse=True)


def download(m: dict) -> bytes:
    return _call("GET", f"{API}files/{m['id']}", params={"alt": "media", "supportsAllDrives": "true"}).content


def save(m: dict, before: bytes, after: bytes) -> dict:
    """Replaces the content if nobody changed it since `m`; writes `before` to disk first."""
    if not m.get("capabilities", {}).get("canEdit"):
        raise UserError("this account can only read this notebook")
    if metadata(m["id"]).get("headRevisionId") != m.get("headRevisionId"):
        raise UserError("the notebook changed on Drive in the meantime; nothing was saved.\nnext: `read_notebook` again")
    folder = config.BACKUPS / m["id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**6:06d}.ipynb").write_bytes(before)
    return _call("PATCH", f"{UPLOAD}files/{m['id']}", params={"uploadType": "media", "fields": FIELDS, "supportsAllDrives": "true"},
                 headers={"Content-Type": m.get("mimeType") or MIME}, data=after).json()


def create(name: str, content: bytes) -> dict:
    boundary = f"colab{time.time_ns()}"
    body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
            + json.dumps({"name": name, "mimeType": MIME}).encode()
            + f"\r\n--{boundary}\r\nContent-Type: {MIME}\r\n\r\n".encode() + content + f"\r\n--{boundary}--".encode())
    return _call("POST", f"{UPLOAD}files", params={"uploadType": "multipart", "fields": FIELDS},
                 headers={"Content-Type": f"multipart/related; boundary={boundary}"}, data=body).json()
