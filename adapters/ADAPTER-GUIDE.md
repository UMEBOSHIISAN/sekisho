English | [日本語](ADAPTER-GUIDE.ja.md)

# Writing a sekisho adapter

An adapter is the part of sekisho that lives inside the agent's
environment — and it is deliberately the least powerful part.

## The thinness rules

An adapter does exactly three things:

1. **Protocol conversion** — turn the host's approval hook / tool
   call into a sekisho request (PROTOCOL.md §4–§5) and the decision
   back into the host's answer vocabulary.
2. **Privilege narrowing** — present to the outside only what the
   gated operation needs: structured action fields, redacted display
   text. Never credentials the host happens to hold, never the whole
   environment.
3. **Output normalization** — fold the decision into the evidence
   vocabulary (`decided_by`, choice, digest) so records from every
   adapter read the same.

An adapter holds **no policy and no state**:

- No pattern lists, no allow/deny rules, no auto-approval, no
  caching of decisions. Detection and authorization policy belong to
  the host and the authority, in that order; the moment an adapter
  starts deciding, it has become an authority inside the trust domain
  it was supposed to be checked by.
- No pending store of its own. Pending state lives in the approval
  service; an adapter that keeps its own copy will diverge from it.
- No business logic. If a change feels like "the adapter should also
  check …", it belongs in the host's detection, the spec, or the
  authority — write it there.

## Behaviour contract

- **Fail closed, in the host's own terms.** Any error — unreachable
  service, malformed response, digest/ID mismatch, deadline overrun —
  is surfaced to the host as a transport failure, and the host denies.
  Never fabricate a human "deny" for a service failure: the audit
  trail keeps the two distinct, because they have different fixes.
- **Enforce the binding before answering.** Every response body,
  including `pending`, must echo the request's ID and digest exactly;
  a decision counts only if its choice is in the request's
  `allowed_choices`. Anything else is a failure, not a decision.
- **Respect the (status, body) pairing** of the HTTP binding
  (PROTOCOL.md §5): a `202` with a decided body or a `200` with a
  pending/empty body is a protocol violation.
- **Credentials are explicit.** A configured credential that cannot
  be obtained in the execution context is an explicit failure, never
  a silent downgrade to an unauthenticated call. Unauthenticated
  operation is an operator's explicit opt-in, loopback-only.
- **Hardening defaults.** Refuse redirects; never route a loopback
  endpoint through an environment proxy; cap response sizes; https
  except http on loopback; log `decided_by` with control characters
  stripped and length capped (it is self-declared, not authenticated).

## Jurisdiction note for host integrations

If the host has its own local approver (a heuristic or LLM "smart"
approver), routing a class of actions to the external authority must
**remove that class from the local approver's jurisdiction**: a local
"approve" that ends the flow before the transport is consulted is a
self-approval hole with extra steps. Local *denial* may still
short-circuit. This is a host-side change, not adapter logic — the
Hermes core PR (#164488) is the worked example.

## A reference client

The behaviour contract above is implemented once, as runnable
code, in [`../client/`](../client/): echo and (status, body)
pairing checks, redirect refusal, response caps, explicit
credential failure, and the `TransportFailure` / `NotApproved`
vocabulary. An adapter author can build on it instead of
re-deriving the checklist — or read it as the checklist's worked
example. It is a client, not an adapter for any specific host: the
host-specific half (which hook fires, which vocabulary the answer
folds into) stays with the adapter.

## Conformance checklist

An adapter is sekisho-conformant when:

- [ ] it freezes actions with all effect-determining parameters
      inside `arguments` (PROTOCOL.md §2), and digests them with a
      canonicalizer that passes `spec/digest-vectors.json`;
- [ ] it offers only `once` / `deny` where a stored grant could be
      re-used by the host past the authority (THREAT-MODEL.md §9);
- [ ] every failure mode above ends in the host denying, with the
      failure distinguishable from a human denial in the records;
- [ ] it holds no policy, no state, and no credentials beyond the
      agent-side token it needs to ask.
