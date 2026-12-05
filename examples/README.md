# Examples

## `run_demo.sh` — the whole loop in one script

```bash
bash examples/run_demo.sh
```

Starts the reference approval service (local surface, demo tokens),
runs `demo_agent.py` — a stand-in agent that freezes a git push,
digests it, and waits — decides as the keeper through the operator
API, and watches the agent consume the approval and land the effect.
Then the reconciler checks the gate record against the resulting
world state twice: clean (exit 0), and with a deliberate unrecorded
merge added — which **must** be detected (exit 2). Everything runs in
a temp sandbox on loopback.

The demo tokens (`demo-agent-token` / `demo-operator-token`) are
written into a throwaway config by the script itself; they are
illustrative values, not credentials.

Honesty note: the demo agent writes its own gate record — one
process plays both the agent and the recorder, to keep the loop
readable in one script. In a deployment the record is written on
the approval-authority side, where the agent cannot forge or
rewrite it (see `../reconciler/README.md`). The demo shows the
shape of the loop, not its trust placement.

## `wrap_tool_call.py` — the generic adapter shape

The second worked adapter (after Hermes): a plain function call
wrapped with the reference client's `run_gated` — freeze → ask →
consume → effect in a few lines, against a service you started
yourself (see the top-level README's "Run it for real"). It holds
no policy and cannot stop the agent from calling the function
directly; it is the Level 1 integration shape, nothing more.
