[English](PATTERNS.md) | [日本語](PATTERNS.ja.md)

# Adapter patterns for other stacks

**Status: patterns, not integrations.** Nothing on this page has
been tested against a real host. The hook and guardrail APIs of
the stacks below change between versions, and an untested sketch
presented as an "adapter" is exactly the overclaim this project
refuses to make (see `../CONTRIBUTING.md`). What this page gives
is the *shape* each integration must take, derived from
`ADAPTER-GUIDE.md`'s checklist, plus the fail-open modes each
stack is known to have — which a deployment's coverage statement
(`../docs/COVERAGE.md`) must name before the pattern is used.
When a pattern here is implemented and tested against a pinned
host version, it graduates to its own directory with tests, the
way `webhook/` did.

## The shape every pattern follows

Whichever stack: the tool's effect is wrapped so that the only
path to it is freeze → ask → wait → consume → effect, using the
reference client (`../client/`) or the webhook adapter
(`webhook/`) as the transport. The wrapper holds no policy, no
cached decisions, and no credentials beyond the service's agent
token. A denial, an expiry, an unreachable service, or a malformed
answer ends in the tool not running, with the stack's own error
surface reporting a refusal — never a silent success.

## Claude Code (pre-tool-use hook)

Shape: a `PreToolUse` hook receives the pending tool call as
JSON; the hook freezes `{tool name, input}` as the action, runs
the gate, and answers the host with allow only after consumption
— deny (or a hook error, which the host treats as a block) on
every other outcome.

Fail-open modes to name in coverage:

- Permission modes that skip hooks entirely (the
  bypass-permissions mode) never reach the gate: every tool call
  in such a session is ungated, by the host's design.
- "Always allow" answers the host remembers for a tool or a
  command prefix are sticky grants inside the agent's trust
  domain (PROTOCOL §4's leak); a gated deployment must not use
  them for gated exits.
- A hook that times out or crashes must be configured to block,
  not to pass the call through.

## OpenAI Agents SDK

Shape: wrap each function tool's callable — the wrapper freezes
`{tool name, arguments}`, gates, and only then invokes the real
callable — or place the same wrap at the point the deployment
registers its tools, so no unwrapped registration survives.

Fail-open modes to name in coverage:

- Any code path that holds a direct reference to the unwrapped
  callable (another tool, a test harness, a second agent) bypasses
  the gate; the wrap is only as strong as the registration
  discipline.
- Human-approval features built into agent frameworks are
  same-domain approvals (the agent's own process asks and
  records); they are not an external authority and must not be
  described as one.

## LangGraph

Shape: gate inside the tool node — freeze the call at node entry,
run the gate, invoke the tool only on a consumed approval — or as
a wrapper around the tool objects the graph is compiled with.

Fail-open modes to name in coverage:

- Framework "interrupt" approvals pause the graph and resume on
  an answer recorded in the graph's own state: same-domain, and
  the resume path accepts whatever the state says. That is a
  Level 1 convenience, not an external gate.
- A graph compiled from unwrapped tools, or a node that catches
  the gate's refusal and continues, fails open inside the
  framework; the refusal must propagate as the node's result.
