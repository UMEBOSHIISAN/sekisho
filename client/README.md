# Reference client

The adapter-side half of the protocol, as runnable code:
`sekisho_client.py` is the conformance checklist of
[`../adapters/ADAPTER-GUIDE.md`](../adapters/ADAPTER-GUIDE.md)
implemented once, so an adapter author does not have to re-derive
it. It is deliberately thin — protocol conversion and output
normalization only. No policy, no pattern lists, no caching of
decisions, no state of its own.

What it enforces before it answers its host (PROTOCOL.md §5):

- every response body — including a `pending` one — must echo the
  request's ID and digest exactly;
- the (status, body) pairing: a `202` must carry a pending body, a
  `200` a decision body; anything else is a protocol violation;
- a decision counts only if its `choice` is in the request's
  `allowed_choices`;
- redirects are refused, no environment proxy is used, response
  bodies are capped at 64 KiB, the endpoint must be https except
  http on loopback;
- a configured credential that cannot be obtained is an explicit
  `TransportFailure`, never a silent unauthenticated call.

Failures keep the protocol's vocabulary: `TransportFailure` (the
service or the path to it failed — never rewritten into a human
"deny") and `NotApproved` (the gate answered: `denied`, `expired`,
or a persistent choice this client does not consume). In every
failure mode the effect does not run.

## Usage

```python
from sekisho_client import SekishoClient

client = SekishoClient("http://127.0.0.1:8931",
                       token_env="SEKISHO_AGENT_TOKEN")

action = {"method": "git", "name": "push",
          "arguments": {"repository": "example-org/example-repo",
                        "branch": "feature/demo", "force": False}}

decision, result = client.run_gated(action, lambda: do_the_push())
```

`run_gated` is the whole loop: freeze → ask → wait → consume →
effect. The effect runs only after the approval is consumed, and
only for the single-use choice `once`. Lower-level `ask` /
`status` / `wait` / `consume` are there for hosts whose turn
lifecycle needs the steps separately. The worked example is
[`../examples/wrap_tool_call.py`](../examples/wrap_tool_call.py);
the demo agent ([`../examples/demo_agent.py`](../examples/demo_agent.py))
is built on this client too.

This client runs **inside the agent's trust domain** (Level 1 in
`../docs/HARDNESS.md`): it makes the gate unavoidable *on the path
the agent is given*, and it cannot stop the agent from calling the
underlying operation directly. That bypass is the reconciler's job
to notice.

## The HTTP binding, in curl

The same loop without the client, against the reference service
(demo tokens; captured 2026-12-06):

```console
$ POST /v1/approval-requests            (agent token)
{"request_id": "curl-demo-1", "request_digest": "9e4413cf…", "action_digest": "9e4413cf…", "binding": "action", "status": "pending"}
HTTP 202

$ POST /v1/approval-requests/curl-demo-1/decision   (operator token, choice=once)
{"request_id": "curl-demo-1", "request_digest": "9e4413cf…", "action_digest": "9e4413cf…", "binding": "action", "status": "decided", "choice": "once", "decided_by": "keeper"}
HTTP 200

$ POST /v1/approval-requests/curl-demo-1/consume    (agent token)
{"request_id": "curl-demo-1", "action_digest": "9e4413cf…", "status": "consumed", "choice": "once", "decided_by": "keeper"}
HTTP 200

$ POST /v1/approval-requests/curl-demo-1/consume    (again)
{"error": "already consumed"}
HTTP 409
```

(Digests abbreviated here; the service echoes the full 64 hex
characters, and the client checks them in full.)

## Tests

```bash
python3 -m unittest discover -s client/tests
```

The happy paths run against the real reference service; the binding
checks run against a deliberately broken stub, because a conforming
service never produces an out-of-contract answer. This suite is not
yet wired into CI (the CI workflow runs the four commands in the
top-level README); the client is exercised end-to-end in CI through
the demo, which is built on it.
