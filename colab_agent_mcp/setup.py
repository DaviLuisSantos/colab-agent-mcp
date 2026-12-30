"""One-time setup, run inside the container: `colab-agent login`, `colab-agent project <id>`, `colab-agent drive`."""
import os
import re
import subprocess
import sys
from urllib.parse import parse_qs, urlparse

from google.auth.transport.requests import AuthorizedSession
from google_auth_oauthlib.flow import Flow

from . import cli, config, drive

REDIRECT = "http://localhost:8765/"


def login() -> None:
    cli.prepare()
    subprocess.run([*config.CLI, "sessions"], env=cli.environment(), cwd="/tmp")
    if not cli.logged_in():
        raise SystemExit("not logged in")
    print("Logged in to Colab.")


def project(project_id: str) -> None:
    """Read-only check against the Colab API; the id is saved only if it works."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{4,29}", project_id):
        raise SystemExit("invalid project id (use the id, not the name)")
    if not cli.logged_in():
        raise SystemExit("log in first: colab-agent login")
    r = subprocess.run([*config.CREATE, "check"], env=cli.environment() | {"COLAB_MCP_PROJECT": project_id}, cwd="/tmp")
    if r.returncode:
        raise SystemExit(r.returncode)
    (config.STATE / "project").write_text(project_id + "\n")
    print("Saved. L4, G4, A100 and H100 are now requested through the Colab API.")


def code_from(pasted: str, state: str) -> str:
    q = parse_qs(urlparse(pasted.strip()).query)
    if "error" in q:
        raise SystemExit(f"Google returned an error: {q['error'][0]}")
    if "code" not in q:
        raise SystemExit(f"no code found: paste the whole address, starting with {REDIRECT}")
    if q.get("state", [""])[0] != state:
        raise SystemExit("this address belongs to another attempt; run again and use the new link")
    return q["code"][0]


def authorize_drive() -> None:
    secret = config.CREDENTIALS / "client_secret.json"
    if not secret.is_file():
        raise SystemExit("missing state/credentials/client_secret.json (OAuth client of type Desktop app)")
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"  # the granted scope is checked below
    flow = Flow.from_client_secrets_file(str(secret), drive.SCOPES, redirect_uri=REDIRECT)
    url, state = flow.authorization_url(access_type="offline", prompt="consent")
    print(f"\n1. Open this link and sign in with the account that owns the notebooks:\n\n{url}\n\n"
          f"2. Allow access to Google Drive.\n3. The last page ({REDIRECT}...) will not load. That is expected: copy its address.\n")
    flow.fetch_token(code=code_from(input("Paste the address here: "), state))
    creds = flow.credentials
    if not creds.refresh_token:
        raise SystemExit("Google did not return a refresh token; run again")
    if drive.SCOPES[0] not in (creds.granted_scopes or creds.scopes or []):
        raise SystemExit("the Drive permission was not granted; run again and tick it")
    r = AuthorizedSession(creds).get(drive.API + "about", params={"fields": "user(emailAddress)"}, timeout=30)
    if r.status_code != 200:
        raise SystemExit(f"Drive refused ({r.status_code}): {r.json().get('error', {}).get('message', 'no details')}")
    drive.save_token(creds)
    print(f"\nDone: notebooks of {r.json()['user']['emailAddress']} are available.")


def main() -> None:
    match sys.argv[1:]:
        case ["login"]:
            login()
        case ["project", project_id]:
            project(project_id)
        case ["drive"]:
            authorize_drive()
        case _:
            raise SystemExit("usage: colab-agent login | project <google-cloud-project-id> | drive")


if __name__ == "__main__":
    main()
