# Positioning: sekisho next to the closest existing work

This page compares sekisho with the closest existing systems on the
axes sekisho itself is built on. Every cell is **as documented by
the system's own makers**, compiled in December 2026 from their
public documentation (surveyed in the project's landscape research;
primary sources are listed under each entry). Nothing here was
independently tested by this project. **"Not documented" means the
maker's public documentation does not state the property — not
that the property is absent.** This is a map of documented
differences, not a ranking: several systems below do things
sekisho does not try to do, and the last section says where
sekisho is weaker.

Axes: **Gates** — what actions are stopped for approval.
**Authority** — where the decision lives relative to the agent.
**Digest** — the approval is bound to the exact frozen action's
content. **Single-use** — one approval spends on one execution.
**Fail-closed** — timeout / unreachable authority / bad config ⇒
no execution. **Reconciliation** — the approval records are
compared afterwards against external ground truth.

## The comparison

### IETF draft-lee-wimse-local-tool-call-proof-01 (standard draft, not a product)

- Gates: any local MCP tool call, including shell/files.
- Authority: a Call Authority outside the agent process, holding
  all keys; the tool server enforces.
- Digest: **documented** — SHA-256 over the RFC 8785 canonical
  `{method, name, arguments}`; the approver approves the specific
  Action Digest.
- Single-use: **documented** — the proof is short-lived (profiles
  SHOULD be ≤ 30 s) and verification consumes it; replay is
  rejected.
- Fail-closed: **documented** — the tool server MUST reject if the
  proof is missing/invalid or the authority unreachable; the
  authority MUST deny issuance with no valid policy loaded.
- Reconciliation: **not documented** — an audit log at the
  authority; no comparison against external state is specified.
- Source: https://datatracker.ietf.org/doc/draft-lee-wimse-local-tool-call-proof/

### PortcullisMCP (open source) with the EnforceAuth pattern

- Gates: MCP tool calls to enterprise backends (GitHub, databases,
  APIs).
- Authority: separate Gate/Keep/Guard binaries plus an OPA policy
  decision point, outside the agent.
- Digest: **documented in effect** — the Guard issues a signed
  escalation JWT "bound to exact tool arguments", short-lived and
  argument-specific.
- Single-use: **not documented** — the token is short-lived and
  retry-carried; single-use consumption is not claimed.
- Fail-closed: **documented** — "if OPA is unavailable, Keep does
  not forward MCP requests"; the Guard sits behind SSO so the agent
  cannot self-approve.
- Reconciliation: **not documented** — central OPA decision logs,
  cross-referenced; no comparison against backend state.
- Source: https://docs.enforceauth.com/tools/mcp-authorization-gateway

### obstat (small open-source library)

- Gates: Python/MCP tool functions via a `@guard` decorator.
- Authority: **in-process** library plus local files — not outside
  the trust domain by itself.
- Digest: **documented** — the approval carries tool, subject,
  resource, and a digest of the arguments.
- Single-use: **documented** — enforced in one transaction;
  900 s TTL.
- Fail-closed: **documented** — default deny; a missing policy file
  is an error, not an allow; the decision record is `fsync`'d
  before the tool body runs.
- Reconciliation: **not documented** — the author states the
  inverse honestly: a path that reaches the resource another way
  "leaves nothing behind"; the hash-chained log verifies edits and
  deletions (not tail truncation).
- Source: https://pypi.org/project/obstat/

### GitHub protected branches / rulesets

- Gates: merges (and, via "require a pull request", direct pushes)
  to protected branches only.
- Authority: GitHub itself — genuinely outside the agent.
- Digest: **documented as an analogue** — GitHub records the state
  of the diff at approval time; with *dismiss stale approvals* and
  *require approval of the most recent push*, a changed diff
  invalidates the approval. Not a content digest of an action.
- Single-use: **documented in effect** — the approval is spent by
  merging that PR state; new pushes need re-approval if configured.
- Fail-closed: **documented for the protected branch if configured
  strictly** (required reviews and checks, "do not allow
  bypassing"); bypass actors exist by design.
- Reconciliation: **not documented** — the merged state and audit
  log are queryable ground truth, but GitHub performs no
  authority-vs-host reconciliation.
- Source: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/managing-a-branch-protection-rule

### TrueFoundry MCP Tool Approvals (commercial gateway)

- Gates: MCP `tools/call` through its gateway (deletes, external
  communications, production mutation are the stated use cases).
- Authority: the gateway holds the call; approvers act in the
  TrueFoundry UI, Slack, PagerDuty, Teams, email, or webhook.
- Digest: **not documented** — policy matches by MCP server + tool
  name; the pending request shows the arguments, but the grant is
  not bound to an argument digest.
- Single-use: **optional, documented** — the `Once` validity mode
  is a single execution; the alternative is time-based grants
  covering all calls by that requester + server + tool until
  expiry. The vendor's own writing warns a time grant "should not
  be described as a fresh human review of every later argument
  set".
- Fail-closed: **not documented** for gateway-unreachable or
  bad-config cases in the docs read; a pending or denied request
  does not execute.
- Reconciliation: **not documented** — approval metadata and
  request history only.
- Source: https://www.truefoundry.com/docs/ai-gateway/mcp/mcp-tool-approval

### Microsoft Agent Governance Toolkit / Agent Control Specification (open source, preview)

- Gates: any tool call / message send / delegation via a `govern()`
  wrapper or framework adapters; an MCP gateway spec is included.
- Authority: **split** — ACS is a stateless decision runtime that
  can run separately, but the host/framework is the enforcement
  point, in the agent's process by default.
- Digest: **not documented.**
- Single-use: **not documented** — `require_approval` / STEP_UP is
  a verdict the host resolves; no bound, consumable token is
  documented.
- Fail-closed: **documented at the decision layer** — runtime
  errors return `deny` and apply no transform; bypassing the
  wrapper bypasses the gate.
- Reconciliation: **not documented** — tamper-evident audit of
  decisions; no comparison against external state.
- Source: https://microsoft.github.io/agent-governance-toolkit/

### LangGraph / LangChain human-in-the-loop middleware (framework)

- Gates: the tools listed in `interrupt_on` (file writes, SQL,
  sends, …).
- Authority: **inside the agent application** — the host app that
  runs the graph approves and resumes; state in the checkpointer.
- Digest: **not documented** — `approve` executes the original
  arguments, but `edit` is a first-class decision: the approver may
  modify the arguments before execution.
- Single-use: **not documented** — a decision answers one interrupt;
  nothing is cryptographically consumed.
- Fail-closed: **not documented** — an unanswered interrupt waits
  indefinitely; the docs' own hazard: the `when` predicate re-runs
  on resume and can make the tool run despite a `reject`.
- Reconciliation: **not documented** — application logging only.
- Source: https://docs.langchain.com/oss/python/langchain/human-in-the-loop

### OpenAI Agents SDK human-in-the-loop (framework)

- Gates: function tools, `ShellTool`, `ApplyPatchTool`, and MCP
  tools marked `needs_approval` / `require_approval`.
- Authority: **inside the agent application** — `state.approve()` /
  `reject()` in host code.
- Digest: **not documented** — decisions are scoped to the specific
  call ID, which binds to that call object, not to a hash of its
  content.
- Single-use: **explicitly not, if you opt in** — `always_approve`
  creates sticky decisions persisting for the run; for shell /
  apply-patch the SDK "does not prompt again or re-evaluate".
- Fail-closed: **partially documented** — callable approval rules
  fail closed on malformed arguments (manual approval required);
  there is no external authority to be unreachable.
- Reconciliation: **not documented.**
- Source: https://openai.github.io/openai-agents-python/human_in_the_loop/

### Claude Agent SDK / Claude Code permissions (framework / host)

- Gates: built-in tools (Bash, Write, Edit, …) and MCP tools.
- Authority: **inside the host process** — hooks, deny/ask/allow
  rules, permission modes, and the `canUseTool` callback.
- Digest: **not documented** — `canUseTool` / hooks can allow with
  modified input; no digest.
- Single-use: **not documented.**
- Fail-closed: **mixed by design** — `dontAsk` converts prompts to
  denials, but `bypassPermissions` is a documented mode that runs
  tools without prompts.
- Reconciliation: **not documented** — audit hooks are do-it-
  yourself; no comparison against external state.
- Source: https://code.claude.com/docs/en/agent-sdk/permissions

### sekisho (this project)

- Gates: any action the host routes through the gate — the
  protocol is action-agnostic. Reference integrations: git exits
  (push / PR create / merge — the demo agent and the evidence
  bridge) and arbitrary shell commands (via
  `examples/sekisho_run.py`).
- Authority: a separate approval service in a separate trust
  domain — a deployment property the protocol specifies (see
  `../docs/THREAT-MODEL.md` for exactly what that does and does
  not buy).
- Digest: **documented** — RFC 8785 (JCS) canonicalisation +
  SHA-256 over `{method, name, arguments}`, specified in
  `../spec/PROTOCOL.md` with conformance vectors, and recomputed
  by the service for the bound shape.
- Single-use: **documented** — consume-once against the ledger,
  with a hash-chained evidence log.
- Fail-closed: **documented** — expiry, unreachable authority, and
  malformed configuration all refuse; the reference service refuses
  to start on a bad config or a broken evidence chain. Specified
  in PROTOCOL.md §6 and covered by the test suites.
- Reconciliation: **documented** — the reconciler compares gate
  records against the git host's actual state in both directions,
  with an ancestry-aware superseded classification and a
  `git ls-remote` provider whose limits are stated in
  `../reconciler/README.md`.

## Where sekisho is weaker

- **Adoption surface.** The framework SDKs above are in-process in
  every major agent framework today. sekisho is a service plus a
  thin client: the host must integrate deliberately. There is no
  drop-in middleware for LangGraph, the OpenAI SDK, or the Claude
  SDK in this repo.
- **No policy engine.** There is no Rego/Cedar-style policy
  language, no routing rules, no trust ceilings. The human is the
  policy. Gateways like PortcullisMCP and TrueFoundry document
  substantially richer policy machinery.
- **No portable signed proof.** The IETF draft's approval is a
  short-lived (≤ 30 s) cryptographic proof the tool server verifies
  offline. sekisho's approval is a record held by the service,
  consumed over the wire, with minute-scale TTLs — simpler, and
  dependent on the service being reachable at consume time.
- **Enforcement is deployment discipline for git.** GitHub rulesets
  enforce on the host itself. sekisho's git gating depends on the
  agent using the gated path; the backstop is reconciliation after
  the fact, which detects rather than prevents (stated in
  `CLAIMS.md`, not discovered here).
- **Approval surfaces are minimal.** A local page and a generic
  HTTP queue contract — no Slack/PagerDuty/email approval flows of
  the kind TrueFoundry documents.
- **Maturity.** sekisho is a young, single-maintainer reference
  implementation with no adoption evidence. Several systems above
  are backed by vendors or standards bodies; obstat is simpler to
  adopt for a single Python process (one decorator, no service).

## Method note

Compiled December 2026 from the makers' own documentation, as
surveyed in this project's landscape research (two survey rounds,
primary vendor/framework documentation read for the candidates
above). Vendor claims are reported as claims. If a maker's
documentation has changed since, the cell is stale, not wrong on
purpose — corrections are welcome as issues.
