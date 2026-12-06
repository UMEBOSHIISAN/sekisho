#!/usr/bin/env python3
"""sekisho Level 2 reference executor.

The executor is the component a Level 2 deployment (see
`../docs/HARDNESS.md`) puts on the far side of the gate: it holds
the agent credential for the approval service, and it is the only
component that turns an approval into an effect. The agent's whole
input is a *job* — a frozen action, optionally with the digest and
request ID it computed. The executor:

1. validates the action against its dispatch table and the
   handler's argument rules — an action it cannot execute is
   refused at intake, before the keeper is bothered;
2. recomputes the digest itself and refuses a job whose stated
   digest disagrees (`digest-mismatch`);
3. refuses a request ID it has already executed (`replay`);
4. asks the approval service, waits for the keeper's decision,
   and **consumes** the approval — execution happens only on a
   consumed approval, never on a decision alone;
5. executes exactly the bound action through the narrowest
   mechanism each handler has: an argv array passed to
   `subprocess` with no shell, so no part of the action is ever
   reinterpreted as shell syntax;
6. appends an execution record to its own hash-chained log
   (`spec/evidence_chain.py`), carrying the approval's
   `request_id` and `action_digest` — the join keys the
   reconciler's `--evidence` check and the evidence bridge use —
   so every execution links back to the service's evidence chain.

Refusals are first-class: every refusal carries a named reason
(`digest-mismatch`, `replay`, `unknown-action`,
`invalid-arguments: …`, `not-approved:denied`,
`not-approved:expired`, `consume-failed: …`,
`execution-log-broken: …`) and is written to the execution log,
except a refusal caused by the log itself being unverifiable, in
which case nothing is written and nothing runs.

What this is *not*: a deployment. The separation that makes
Level 2 real — a different OS user owning this process and the
credentials, the agent's copies revoked — is an operator step
this code cannot perform on its own behalf. See README.md's
threat-model section for exactly what this executor does and
does not defend.

Stdlib only.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "client"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spec"))

import evidence_chain as _chain  # noqa: E402
import jcs as _jcs  # noqa: E402
from sekisho_client import (  # noqa: E402
    NotApproved, SekishoClient, TransportFailure,
)

EXIT_REFUSED = 3
EXIT_TRANSPORT = 2

_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*\Z")


class Refusal(Exception):
    """The executor refused the job. `reason` is the named reason,
    recorded verbatim in the execution log."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


# ------------------------------------------------------------------
# Handlers. Each handler validates its arguments at intake (before
# any approval is requested) and runs the effect after consumption.
# `run` returns (exit_code, output_tail). Nothing here ever builds
# a shell string: every effect is an argv array with shell=False.
# ------------------------------------------------------------------

def _check_token(value, field):
    if not isinstance(value, str) or not _TOKEN.fullmatch(value) \
            or ".." in value or "//" in value \
            or value.endswith("/") or value.endswith(".lock"):
        raise Refusal(
            f"invalid-arguments: {field} {value!r} is not an "
            "acceptable name (letters, digits, '.', '_', '-', '/' "
            "only; no '..', no leading dash, no option-like value)")


def _git_push_validate(args, runner):
    if not isinstance(args, dict):
        raise Refusal("invalid-arguments: arguments must be an object")
    repo = args.get("repository")
    if not isinstance(repo, str) or not repo:
        raise Refusal(
            "invalid-arguments: repository must name a local "
            "working tree the executor's user owns")
    if not Path(repo).is_dir():
        raise Refusal(
            f"invalid-arguments: repository {repo!r} is not a directory")
    probe = runner(["git", "-C", repo, "rev-parse", "--git-dir"],
                   capture_output=True, text=True)
    if probe.returncode != 0:
        raise Refusal(
            f"invalid-arguments: repository {repo!r} is not a git "
            "working tree")
    _check_token(args.get("branch"), "branch")
    _check_token(args.get("remote", "origin"), "remote")
    if "force" in args and not isinstance(args["force"], bool):
        raise Refusal("invalid-arguments: force must be a boolean")


def _git_push_run(args, runner):
    argv = ["git", "-C", args["repository"], "push"]
    if args.get("force"):
        argv.append("--force-with-lease")
    argv += [args.get("remote", "origin"), args["branch"]]
    done = runner(argv, capture_output=True, text=True)
    tail = (done.stderr or done.stdout or "").strip()[-200:]
    return done.returncode, tail


def _process_exec_validate(args, runner):
    argv = args.get("argv") if isinstance(args, dict) else None
    if not isinstance(argv, list) or not argv \
            or any(not isinstance(a, str) or not a for a in argv):
        raise Refusal(
            "invalid-arguments: argv must be a non-empty list of "
            "non-empty strings (it is executed without a shell, "
            "exactly as given)")


def _process_exec_run(args, runner):
    done = runner(list(args["argv"]), shell=False,
                  capture_output=True, text=True)
    tail = (done.stdout or "").strip()[-200:]
    return done.returncode, tail


HANDLERS = {
    ("git", "push"): (_git_push_validate, _git_push_run),
    ("process", "exec"): (_process_exec_validate, _process_exec_run),
}


class Executor:
    """Consume + execute as one step, against one approval service.

    `client` is anything with the reference client's ask / wait /
    consume surface (the reference client, or a test double).
    """

    def __init__(self, client, log_path, handlers=None, runner=None,
                 now_fn=time.time):
        self.client = client
        self.log_path = Path(log_path)
        self.handlers = handlers if handlers is not None else HANDLERS
        self.runner = runner if runner is not None else subprocess.run
        self.now_fn = now_fn
        self._entries = self._load_log()
        self._seq = len(self._entries)
        self._prev = (_chain.GENESIS if not self._entries
                      else self._entries[-1]["chain"])

    # -- the executor's own chained log ------------------------------
    def _load_log(self):
        if not self.log_path.exists():
            return []
        entries = []
        for line in self.log_path.read_text(
                encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                entries.append(json.loads(line))
            except ValueError:
                raise Refusal(
                    "execution-log-broken: a line is not valid JSON; "
                    "refusing to run against an unverifiable log")
        try:
            _chain.verify_entries(entries, source="execution log")
        except _chain.ChainError as e:
            raise Refusal(f"execution-log-broken: {e}")
        return entries

    def _record(self, event, **fields):
        # ts is an ISO-8601 string, as in the service's evidence:
        # the chain canonicalizes with jcs, which admits no floats.
        ts = datetime.fromtimestamp(self.now_fn(),
                                    timezone.utc).isoformat()
        entry = {"ts": ts, "event": event}
        entry.update(fields)
        line = _chain.chain_line(entry, self._seq, self._prev)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._entries.append(line)
        self._seq += 1
        self._prev = line["chain"]
        return line

    def _refuse(self, reason, **fields):
        self._record("refused", reason=reason, **fields)
        raise Refusal(reason)

    # -- the gate ------------------------------------------------------
    def execute_job(self, job):
        """Run one job through intake → ask → wait → consume →
        execute. Returns the execution record entry on an executed
        or execution-failed outcome; raises Refusal (recorded) or
        TransportFailure (nothing executed) otherwise."""
        if not isinstance(job, dict) or not isinstance(
                job.get("action"), dict):
            raise Refusal("invalid-job: a job is an object carrying "
                          "an action object")
        action = job["action"]
        method, name = action.get("method"), action.get("name")
        if not isinstance(method, str) or not isinstance(name, str) \
                or not isinstance(action.get("arguments"), dict):
            raise Refusal(
                "invalid-action: an action needs string method and "
                "name and an arguments object")
        try:
            digest = _jcs.action_digest(action)
        except ValueError as e:
            raise Refusal(f"invalid-action: not digestible: {e}")
        request_id = job.get("request_id") or uuid.uuid4().hex
        fields = {"request_id": request_id, "action_digest": digest,
                  "method": method, "name": name}

        handler = self.handlers.get((method, name))
        if handler is None:
            self._refuse(
                "unknown-action: this executor executes only "
                + ", ".join(f"{m}/{n}" for m, n in
                            sorted(self.handlers)),
                **fields)
        validate, run = handler
        try:
            validate(action["arguments"], self.runner)
        except Refusal as e:
            self._refuse(e.reason, **fields)
        if "action_digest" in job and job["action_digest"] != digest:
            self._refuse(
                "digest-mismatch: the job's stated digest does not "
                "match the action it carries; refusing before asking",
                **fields)
        if any(e.get("event") == "executed"
               and e.get("request_id") == request_id
               for e in self._entries):
            self._refuse(
                "replay: this request_id was already executed by "
                "this executor; an approval is spent once", **fields)

        created = self.client.ask(
            action, request_id=request_id,
            display=job.get("display") or {},
            timeout_seconds=job.get("timeout_seconds", 600),
            surface="executor")
        if created.get("status") == "decided":
            decision = created
        else:
            try:
                decision = self.client.wait(
                    request_id, digest,
                    deadline_seconds=job.get("wait_seconds", 300))
            except NotApproved as e:
                self._refuse(f"not-approved:{e.outcome}", **fields)
        if decision.get("choice") == "deny":
            self._refuse("not-approved:denied", **fields)
        if decision.get("choice") != "once":
            self._refuse(
                f"not-approved:{decision.get('choice')!r} is not "
                "the single-use choice this executor spends",
                **fields)
        try:
            self.client.consume(request_id, digest)
        except TransportFailure as e:
            # A decision exists but could not be spent — already
            # consumed, past the deadline, or the service is gone.
            # Named and recorded either way; nothing executes on an
            # unconsumed approval.
            self._refuse(f"consume-failed: {e}", **fields)

        try:
            exit_code, tail = run(action["arguments"], self.runner)
        except OSError as e:
            exit_code, tail = 127, f"effect could not start: {e}"
        event = "executed" if exit_code == 0 else "execution-failed"
        return self._record(event, exit_code=exit_code,
                            output_tail=tail, **fields)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="executor")
    ap.add_argument("--endpoint", required=True,
                    help="approval service base URL")
    ap.add_argument("--token-env", default="SEKISHO_EXECUTOR_TOKEN",
                    help="env var holding the executor's agent "
                         "credential for the service")
    ap.add_argument("--log", required=True,
                    help="execution log path (hash-chained JSONL)")
    ap.add_argument("job", help="job JSON file, or - for stdin")
    args = ap.parse_args(argv)

    raw = sys.stdin.read() if args.job == "-" else \
        Path(args.job).read_text(encoding="utf-8")
    try:
        job = json.loads(raw)
    except ValueError as e:
        print(f"executor: job is not valid JSON: {e}", file=sys.stderr)
        return 1
    token = os.environ.get(args.token_env)
    try:
        executor = Executor(SekishoClient(args.endpoint, token),
                            args.log)
        record = executor.execute_job(job)
    except Refusal as e:
        print(f"executor: refused ({e.reason})", file=sys.stderr)
        return EXIT_REFUSED
    except TransportFailure as e:
        print(f"executor: approval transport failed ({e}); "
              "nothing executed", file=sys.stderr)
        return EXIT_TRANSPORT
    print(f"executor: {record['event']} "
          f"request_id={record['request_id']} "
          f"exit_code={record['exit_code']}")
    return record["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
