"""Paths, limits and environment."""
import os
from pathlib import Path

STATE = Path(os.environ.get("COLAB_MCP_STATE", "/state"))
FILES = Path(os.environ.get("COLAB_MCP_FILES", "/files"))   # exchange folder between the server and the VMs
HOME = STATE / "home"             # HOME of the Colab CLI: its token and session list
CREDENTIALS = STATE / "credentials"
JOBS = STATE / "jobs"
BACKUPS = STATE / "notebook-backups"
DB = STATE / "server.sqlite"

# The Colab CLI lives in its own virtualenv, so its dependencies never mix with the server's.
CLI_PYTHON = "/opt/colab/bin/python"
CLI = ("/opt/colab/bin/colab",)
CREATE = (CLI_PYTHON, "-I", str(Path(__file__).parent / "cli_side" / "create_runtime.py"))
ATTACH = (CLI_PYTHON, "-I", str(Path(__file__).parent / "cli_side" / "attach_runtime.py"))

GPUS = ("T4", "L4", "G4", "A100", "H100")
IDLE_MINUTES = int(os.environ.get("COLAB_MCP_IDLE_MINUTES", "30"))
EXTENSIONS = tuple(m for m in os.environ.get("COLAB_MCP_EXTENSIONS", "").split(",") if m)
MAX_WAIT_S = 50                   # MCP clients drop long calls; the rest is collected with `job_result`
CHECK_EVERY_S = 20                # how often a running job is checked against the VM's Jupyter
RESENDS = 3
MAX_OUTPUT = 12_000
MAX_NOTEBOOK = 50 * 1024 * 1024


def project() -> str:
    """Google Cloud project with the Colab API enabled (`colab-agent project <id>`); empty if not set."""
    path = STATE / "project"
    return path.read_text("utf-8").strip() if path.is_file() else ""


class UserError(Exception):
    """An error whose text is ready to be shown to the caller."""
