"""Runs the official Colab CLI as a subprocess, without handing it the server's secrets."""
import json
import re
import subprocess

from . import config

_ANSI = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|_G.*?\x1b\\|\][^\x07]*\x07)", re.S)


def environment() -> dict[str, str]:
    return {"HOME": str(config.HOME), "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
            "COLUMNS": "200", "PYTHONUNBUFFERED": "1", "COLAB_MCP_PROJECT": config.project(),
            "COLAB_CLI_ASSIGN_RETRIES": "0"}  # one request only: retried creations have got accounts blocked


def prepare() -> None:
    """Creates the CLI's home and turns off its update check (the image is read-only)."""
    settings = config.HOME / ".config" / "colab-cli" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    if not settings.exists():
        settings.write_text(json.dumps({"enable_update_check": False}))


def logged_in() -> bool:
    return (config.HOME / ".local/share/python_keyring/keyring_pass.cfg").is_file()


def clean(text: str) -> str:
    """Drops terminal escapes and keeps only the last state of progress bars."""
    text = _ANSI.sub("", text).replace("\r\n", "\n")
    return "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))


def start(command: list[str], output) -> subprocess.Popen:
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, env=environment(),
                            cwd="/tmp", start_new_session=True)


def run(args: list[str], timeout: float = 60, program: tuple[str, ...] | None = None) -> tuple[int, str]:
    try:
        r = subprocess.run([*(program or config.CLI), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, env=environment(), cwd="/tmp", timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"Colab did not answer within {timeout:.0f} s"
    return r.returncode, clean(r.stdout.decode("utf-8", "replace")).strip()
