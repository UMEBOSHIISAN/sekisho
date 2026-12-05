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
