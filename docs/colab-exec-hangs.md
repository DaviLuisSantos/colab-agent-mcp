# Google Colab CLI: `colab exec` hangs forever with no output

`colab exec` in `google-colab-cli` sometimes never returns and prints nothing, even for short code. One cause is that the machine never received the code: the CLI waits for an answer that will not come. You can confirm it by asking the machine's Jupyter server.

We saw it three times in one night on a T4, with version 0.8.1. It is intermittent.

**Reported cause.** When the connection to the machine takes more than 10 seconds to open, the CLI sends the code too early and it is lost. Another user traced this in the source code of 0.8.0: [discussion #264](https://github.com/googlecolab/google-colab-cli/discussions/264). We did not confirm that our three cases had the same cause.

## Rule out the simple causes

- The code waits for input. `input()` and similar calls block.
- The code is running but prints nothing. Use `print(..., flush=True)`.

## Check if the code arrived

`colab status` does not help, because it shows the CLI's own bookkeeping. Ask Jupyter instead. The address, token and kernel id are in `~/.config/colab-cli/sessions.json`:

```bash
S=~/.config/colab-cli/sessions.json; NAME=my-session
curl -si -H "X-Colab-Runtime-Proxy-Token: $(jq -r ".\"$NAME\".token" $S)" \
  "$(jq -r ".\"$NAME\".url" $S)/api/kernels/$(jq -r ".\"$NAME\".kernel_id" $S)"
```

| `execution_state` | `last_activity` | Meaning | What to do |
|---|---|---|---|
| `busy` | any | The code is running | Wait |
| `idle` | before your command | The code most likely never arrived | Stop the command and send it again |
| `idle` | after your command | It ran, and the answer was lost | Check its effects before you repeat it |

Compare times on the machine's clock (the `Date` header of the response), not on yours.

colab-agent-mcp makes [this check](../colab_agent_mcp/kernel.py) every 20 seconds while a job runs, and acts only after two in a row agree.
