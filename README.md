# colab-agent-mcp

[![tests](https://github.com/DaviLuisSantos/colab-agent-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/DaviLuisSantos/colab-agent-mcp/actions/workflows/tests.yml)
[![release](https://img.shields.io/github/v/release/DaviLuisSantos/colab-agent-mcp)](https://github.com/DaviLuisSantos/colab-agent-mcp/releases)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**colab-agent-mcp is a self-hosted, headless MCP server that lets AI agents run code on Google Colab GPUs (T4, L4, A100) and edit Colab notebooks.** Run it with Docker on a home server or VPS, and Claude Code or any other MCP client that supports HTTP can share it. No browser tab and no local GPU needed.

It uses Google's official [Colab CLI](https://github.com/googlecolab/google-colab-cli) and fills the gaps that break unattended use. Unofficial project, not affiliated with Google.

## Problems it solves

| Problem | What this server does | Details |
|---|---|---|
| `colab new --gpu L4` or `A100` fails with `Backend returned HTTP 503` after 30 s, but the website connects | Creates the machine through the Colab API and waits until it is ready ([one-time setup](#l4-g4-a100-and-h100)) | [Cause and fix](docs/colab-cli-503-412-gpu.md) |
| The next attempt fails with HTTP 412, `Allocation refused (precondition failed)`, and a paid machine may be left running | Sends a single creation request and asks Colab to delete the machine if a step fails | [Cause and fix](docs/colab-cli-503-412-gpu.md#allocation-refused-precondition-failed-http-412) |
| `colab exec` hangs forever with no output | Checks the machine's Jupyter server and resends only code that did not arrive | [Cause and fix](docs/colab-exec-hangs.md) |
| A forgotten GPU keeps using compute units | Stops a machine after 30 idle minutes, and retries until Colab confirms | [How it works](#how-it-works) |
| The code takes longer than an MCP call can wait | Turns every run into a job, whose output the agent collects later | [Tools](#tools) |

## Quick start

You need Docker and a Google account with Colab. Machines use that account's compute units.

```bash
git clone https://github.com/DaviLuisSantos/colab-agent-mcp && cd colab-agent-mcp
echo "COLAB_MCP_TOKEN=$(openssl rand -hex 32)" > .env
sudo chown -R 1000:1000 state files     # the container's user; skip it if `id -u` prints 1000
docker compose up -d
docker compose exec colab-agent-mcp colab-agent login     # open the link in any browser, paste the code back
curl http://127.0.0.1:8908/health
```

Connect Claude Code (the token is in `.env`):

```bash
claude mcp add --transport http colab http://127.0.0.1:8908/mcp --header "Authorization: Bearer <COLAB_MCP_TOKEN>"
```

For other clients, use that URL and header with the streamable HTTP transport. Then ask: *"Start a T4 on Colab, run nvidia-smi and stop it."*

### L4, G4, A100 and H100

CPU and T4 work right away. For the others, enable the [Colab API](https://console.cloud.google.com/apis/library/colaboratory.googleapis.com) in a Google Cloud project, signed in with the same account, and run:

```bash
docker compose exec colab-agent-mcp colab-agent project <project-id>
```

It only reads: it lists the GPUs your account may use, then saves the project.

### Notebooks on Google Drive

Optional. Enable the Google Drive API, create an OAuth client of type *Desktop app*, save its JSON as `state/credentials/client_secret.json` and run `docker compose exec colab-agent-mcp colab-agent drive`.

## Tools

| Tool | What it does |
|---|---|
| `status` | Compute-unit balance, running machines, recent jobs |
| `machine` | Start a machine, attach to one opened in the browser, stop it, restart its kernel |
| `run_code` | Run Python or `!shell` commands; variables persist between calls |
| `job_result` | State and output of a job, with paging for long output |
| `files` | Move files between a machine and the server's `files/` folder |
| `list_notebooks`, `read_notebook` | Find and read Colab notebooks on Drive |
| `create_notebook`, `edit_notebook` | Preview by default; write only with `save=true` |
| `run_notebook` | Run a whole notebook and optionally save its outputs |

`run_code` and `run_notebook` wait up to 50 seconds. If the job is still going, they return an id for `job_result`.

## What has been tested

On 30 December 2026, with one Google AI Pro account, through the MCP tools:

| Machine | Time to start | Result |
|---|---|---|
| T4 | 5 s | Ran PyTorch, stopped |
| L4 | 34 s | Ran PyTorch, stopped |
| A100 (40 GB) | 35 s | Ran PyTorch, stopped |
| G4 | not started | Refused: Google had no capacity (`NO_RUNTIMES`) |
| H100 | not tested | The account is not eligible |

A 70-minute CPU job, which outlives the one-hour access token of the machine, also completed with all its output, and the machine was stopped at the end. That run used the private version this project comes from.

The automated tests use a fake CLI and fake Google APIs. They cover this server's logic, not changes on Google's side.

## Alternatives

| Project | Choose it if |
|---|---|
| [Google's hosted Colab MCP server](https://developers.google.com/colab/api/reference/mcp) | You want nothing to host, and your client can sign in to Google Cloud. It creates runtimes and runs code |
| [googlecolab/colab-mcp](https://github.com/googlecolab/colab-mcp) | You work with a Colab tab open next to your agent |
| [colab-headless-mcp](https://github.com/hslisten/colab-headless-mcp) | You want a local stdio server, TPUs, or detached jobs with GPU telemetry |
| [Colab-MCP](https://github.com/amgallego8/Colab-MCP) | You want a local stdio server around the Colab CLI, with cell-by-cell notebook tools |
| **colab-agent-mcp** | You want one always-on server that several agents share over HTTP, that stops idle machines by itself and edits notebooks you already have on Drive |

If you need guaranteed capacity, use a cloud GPU provider. Colab can refuse a GPU or end a session at any time.

Use it with a paid plan or a positive compute unit balance. Colab [restricts some uses outside the notebook](https://research.google.com/colaboratory/faq.html#disallowed-activities) for free accounts and forbids others for everyone.

## How it works

```
AI agents ──HTTP + bearer token──► colab-agent-mcp (read-only container)
                                     ├─ jobs (SQLite) ───► Colab CLI ──► Colab machine
                                     ├─ GPU creation ────► Colab API
                                     ├─ watchdog ────────► stops idle machines
                                     └─ notebooks ───────► Google Drive API, .ipynb only
```

- **Stopping.** A machine leaves the list only when Colab confirms it is gone. Until then the stop is retried and `/health` reports `degraded`. Machines opened in the browser are never stopped by the watchdog.
- **Resending.** Code is sent again only if the machine is idle and has shown no activity since the code was sent. If it may have run, the job ends with a warning instead. This is a check of timestamps, not a guarantee.
- **Notebooks.** Saving requires the revision that was read, so another person's change is not overwritten. A local copy is kept first, and no tool deletes notebooks.

### Limits

- The watchdog runs inside this server. If the server is down, machines keep running until it returns or Colab ends them.
- HTTP only, no stdio. No TPUs.
- It relies on internals of Colab CLI 0.8.1, so that version is pinned.

## Security

- The port is published on `127.0.0.1` only, over plain HTTP. Whoever has the token can run code on your Colab account, so reach it remotely through a VPN, an SSH tunnel or a reverse proxy with TLS.
- Google tokens are stored unencrypted in `state/`. Keep that folder private.
- Drive access is optional and broad: editing notebooks you already have needs the full Drive scope. The server only opens `.ipynb` files and never mounts Drive on a machine, but the stored token could reach any file. Skip `colab-agent drive` if you only run code.
- Logs record tool names and timings, never code or output.
- Released images carry a build attestation: `gh attestation verify oci://ghcr.io/daviluissantos/colab-agent-mcp:latest --owner DaviLuisSantos`

Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `COLAB_MCP_TOKEN` | required | Bearer token, 32 characters or more |
| `COLAB_MCP_IDLE_MINUTES` | `30` | Idle time before a machine is stopped |
| `COLAB_MCP_EXTENSIONS` | none | Your own Python modules, separated by commas and mounted under `/app`. Their `start()` runs with the server and can read all its tokens |

## Development

```bash
docker build --target test -t colab-agent-mcp:test . && docker run --rm colab-agent-mcp:test
```

Issues and pull requests are welcome. Please include a test.

Guides that also help without this server: [503 and 412 errors on GPUs](docs/colab-cli-503-412-gpu.md) · [`colab exec` hangs](docs/colab-exec-hangs.md) · [creating a GPU runtime with the Colab API](docs/colab-api-create-gpu-runtime.md)

## License

[MIT](LICENSE)
