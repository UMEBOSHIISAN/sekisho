[English](README.md) | [日本語](README.ja.md)

# Generic HTTP tool-call adapter

Many agent stacks can do exactly one thing reliably: make an HTTP
POST. This adapter is the gate for those stacks. It listens for
tool calls over HTTP, freezes each call as the action
`{"method": "webhook", "name": <tool>, "arguments": <arguments>}`,
runs it through the approval service with the hardened reference
client (freeze → ask → wait → consume), and only then invokes the
tool's handler — a Python callable the deployment registers. The
handler's return value is the HTTP response.

## Protocol

```http
POST /v1/tool-calls
Authorization: Bearer <caller credential, if configured>
{"tool": "send_message",
 "arguments": {"to": "…", "body": "…"},
 "request_id": "optional"}
```

| Response | Meaning |
| --- | --- |
| `200 {"status": "executed", "result": …}` | Approved, consumed, handler ran. |
| `403 {"status": "not-approved", "outcome": …}` | The gate answered no (denied, expired, or a persistent choice this adapter does not spend). The handler did not run. |
| `404 {"status": "unknown-tool"}` | No handler is registered under that name. Refused before asking — an unregistered tool never reaches the keeper. |
| `401` | The caller credential is missing or wrong. |
| `400` | The call body is malformed. |
| `502 {"status": "transport-failure", …}` | The approval service was unreachable or answered out of contract. The handler did not run. |

## Verified scope

This adapter is **tested end to end against the reference
approval service in this repository**, with in-process handlers:
an approved call runs its handler once, after consumption; a
denied call never runs it; an unknown tool is refused before any
request reaches the service; a wrong caller credential is
refused; a dead service is a transport failure, not an approval.
That is the whole claim. Wiring a specific agent stack to POST
here is deployment code, and any stack-side path that invokes the
tool without this endpoint is outside the gate (state it in
`../../docs/COVERAGE.md`). For the shapes of specific stacks —
and the fail-open modes each one must name — see
`../PATTERNS.md`, which is patterns, not tested integrations.

## Running it

```bash
SEKISHO_AGENT_TOKEN=… python3 webhook_adapter.py \
    --endpoint http://127.0.0.1:8931
```

The CLI registers exactly one tool, `echo`, as a smoke test. Real
deployments import `ToolGate` and register their own handlers:

```python
gate = ToolGate(SekishoClient(endpoint, token), {
    "send_message": send_message,   # your callable
})
server = build_server(gate, "127.0.0.1", 8740,
                      caller_token=caller_token)
```

Set a caller credential (`--caller-token-env`) whenever the
endpoint is reachable by anything but the one stack it serves:
the caller credential is what keeps a random local process from
spending the keeper's attention — it is not an approval, and it
never substitutes for one.
