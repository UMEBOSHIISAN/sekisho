# Scheduled reconciliation (example)

Reconciliation only protects you if it runs. This is a template for
running the reconciler (`../reconciler/`) on a schedule, on a host
the agent cannot reach — the whole point is that the checker does
not live inside the environment it checks.

## systemd (service + timer)

`/etc/systemd/system/sekisho-reconcile.service`:

```ini
[Unit]
Description=sekisho reconciler (read-only)
After=network-online.target
OnFailure=sekisho-reconcile-alert@%n.service

[Service]
Type=oneshot
User=sekisho-check
WorkingDirectory=/srv/sekisho
ExecStart=/usr/bin/python3 /srv/sekisho/reconciler/reconcile.py \
    --config /srv/sekisho/targets.json
StandardOutput=append:/var/log/sekisho/reconcile.jsonl-stream
StandardError=append:/var/log/sekisho/reconcile.log
```

The reconciler prints one JSON report per target on stdout and a
human summary on stderr; the two `append:` files above keep them
separate. Rotate them like any other log.

`/etc/systemd/system/sekisho-reconcile.timer`:

```ini
[Unit]
Description=Run the sekisho reconciler hourly

[Timer]
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target
```

Enable with `systemctl enable --now sekisho-reconcile.timer`.

Exit-code handling needs one honest note: systemd's `OnFailure=`
fires on **any** non-zero exit, and the reconciler has two — **2**
(mismatches found: the alarm this schedule exists for) and **1**
(the reconciliation itself failed: gh error, bad input, missing
file). Both deserve attention, but they are different events, and
the alert path should say which one fired. The wrapper below keeps
them distinct:

`/usr/local/bin/sekisho-reconcile-run`:

```bash
#!/usr/bin/env bash
# Exit 2 = mismatches (page the keeper). Exit 1 = the checker
# itself broke (a different, quieter ticket). Exit 0 = silence.
set -u
OUT="$(mktemp)"
/usr/bin/python3 /srv/sekisho/reconciler/reconcile.py \
    --config /srv/sekisho/targets.json >"$OUT" 2>>/var/log/sekisho/reconcile.log
rc=$?
case "$rc" in
  0) ;;
  2) cat "$OUT" | /usr/local/bin/sekisho-alert "sekisho: unmatched changes found" ;;
  *) echo "reconciler failed (exit $rc)" | /usr/local/bin/sekisho-alert "sekisho: reconciler error" ;;
esac
rm -f "$OUT"
exit "$rc"
```

Point the service's `ExecStart` at the wrapper if you want the
distinction; `sekisho-alert` is deliberately not specified here —
mail, a chat webhook, or a ticket are all fine, as long as a human
actually reads it.

## cron (the same idea, smaller)

```cron
# sekisho reconciler: hourly, alert on mismatch (exit 2) or error (exit 1)
17 * * * * sekisho-check /usr/local/bin/sekisho-reconcile-run
```

cron mails any output to `MAILTO`; the wrapper above prints only on
the paths that need a human, so cron mail and the wrapper's alert
are alternatives, not duplicates — pick one.

## Operational notes

- **Read-only credential.** The reconciler only reads. Give the
  `gh` CLI on the checker host a fine-grained token with
  read-only access to the target repositories (contents/pull
  requests read), stored in the checker user's own `gh` config —
  never the agent's credential, never a write token. For the
  `ls-remote` provider (`--provider ls-remote`), anonymous access
  suffices for public repositories.
- **Independence.** Run it on a different host (or at minimum a
  different user) from the agent and the approval service. A
  checker the agent can stop, edit, or feed is a decoration.
- **Records path.** `targets.json` points at the gate-records file
  the bridge exports (see `../bridge/`); keep the checker able to
  read it and the agent unable to write it.
- **Cadence.** Hourly is a reasonable default; the right interval
  is "shorter than the time an undetected bypass would hurt". The
  detection window is real and stated in `../docs/CLAIMS.md` —
  scheduling tighter does not make reconciliation preventive.
- **Exit 2 is a finding, not a verdict.** It means the records and
  the world disagree. Investigate with the report's JSON (kept in
  the log above) before concluding anything about how.
