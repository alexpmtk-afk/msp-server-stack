# Cabinet token recovery — bounded read-only repair

Installed 2026-12-04; both runtime hashes/receipt independently read back.
Awaiting the next scheduled cycle, not another installation. Canon: `docs/communication/CABINET_TOKEN_CHECK_RECOVERY_20261204.md`.
`before/` is the exact installed two-file baseline, `candidate/` the replacement.
No credentials, provider bodies, business data or Telegram history are included.

Run all network-denied / fixture tests:

    python3 -m unittest discover -s deploy/token-check-recovery -p 'test_*.py' -v

Build the reproducible, hash-pinned administrator bundle:

    python3 deploy/token-check-recovery/build.py

`package/ROOT_COMMAND.txt` contains one physical command. It does NOT run
user-owned Python under root: bounded bytes are pinned by SHA, frozen in a new
root-owned /var/lib snapshot and flat regular-file allowlist checked first.
Only that verified installer can execute. No live token requests or Telegram
sends occur during installation. Code/installation receipt readback and history
checks are local; a new future scheduled cycle remains a separate verification.

The updater refuses unknown baseline hashes, writable/symlinked code, concurrent
collector runs and unexplained partial upgrades. It preserves backups, replaces
the compatible decoder before its caller, and rolls the caller back first on a
known failure. A killed/partial upgrade requires inspection; never erase backup,
COMPLETE/SENT/UNCERTAIN, counters or prior errors to make it run again.

The old service/timer/native-identity/transport hashes are pinned, not rewritten.
Current provider quota behavior was not inferred from a failed response: provider
cooldown is defensive, respects Retry-After, and is bounded by the local budget.
