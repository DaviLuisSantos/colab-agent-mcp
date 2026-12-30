# Create a Google Colab GPU runtime with the API (colaboratory.googleapis.com)

The Colab API (`v1beta`) creates a runtime with `POST /v1beta/runtimes`, which returns an operation that you poll until the machine is ready. Unlike the Colab CLI 0.8.1, it does not fail when an L4 or A100 takes more than 30 seconds to start.

## Requirements

- The [Colab API](https://console.cloud.google.com/apis/library/colaboratory.googleapis.com) enabled in a Google Cloud project that your Colab account can use.
- An OAuth token of that account with the scope `https://www.googleapis.com/auth/colaboratory`.
- The header `X-Goog-User-Project: <project-id>` in every request. Without it, our calls got HTTP 403.

## Steps

```bash
API=https://colaboratory.googleapis.com/v1beta
H=(-H "Authorization: Bearer $TOKEN" -H "X-Goog-User-Project: $PROJECT" -H "Content-Type: application/json")

# 1. What can this account use? Copy a "key" from an entry with "eligible": true.
curl -s "${H[@]}" $API/runtimespecs

# 2. Create it, once. If you must repeat this request, keep the same REQUEST.
REQUEST=$(uuidgen)
curl -s "${H[@]}" -X POST "$API/runtimes?runtimeId=my-l4&requestId=$REQUEST" \
  -d '{"runtimeSpec": {"variant": "VARIANT_GPU", "accelerator": "L4", "shape": "SHAPE_STANDARD"}}'

# 3. Poll with the "name" returned above (operations/...) until "done" is true. It may return before the timeout.
curl -s "${H[@]}" "$API/<name>:wait?timeout=30s"

# 4. Delete it when finished. It uses compute units until then.
curl -s "${H[@]}" -X DELETE "$API/runtimes/my-l4"
```

The finished operation has `response.connectionInfo` with a `url`, a short-lived `token` and its `expireTime`. Send the token as `X-Colab-Runtime-Proxy-Token` to reach the machine's Jupyter server. `GET /v1beta/runtimes/my-l4` returns a new one.

## Errors

| `reason` | Meaning |
|---|---|
| `SERVICE_DISABLED` | The API is not enabled in that project |
| `USER_PROJECT_DENIED` | The Colab account cannot use that project. Use the project id, not its name |
| `NO_RUNTIMES` | Google has no free machine of that type now. Do not retry in a loop |
| `TOO_MANY_ACTIVE_RUNTIMES` | The account already has a machine running |

A complete client, with cleanup when something fails, is in [`create_runtime.py`](../colab_agent_mcp/cli_side/create_runtime.py). We ran these requests on 30 December 2026. Official reference: [Colab API](https://developers.google.com/colab/api/reference/rest).
