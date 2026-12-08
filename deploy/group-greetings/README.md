# Scoped greeting update (2026-12-03)

Owner policy: [GROUP_NAMELESS_GREETINGS.md](../../docs/communication/GROUP_NAMELESS_GREETINGS.md).

The three live handlers are independent installations, not tracked wholesale in
this checkout. `changes.py` and the zero-context `.patch` files record five
personalized openings becoming nameless `Привет!`, plus the two factory-name
updates needed to rebind those existing handlers without restarting Gateway.
The SIG-013 greeting remains a text-mention of the same numeric actor ID so its
selective ForceReply and authorization continue to address the same person.
No database, sender, marketplace, model, schedule or authorization logic changes.
Do not overwrite a live handler with the renderer-only fixtures.

## Offline verification

Run from the repository root:

```
python3 -m unittest discover -s deploy/group-greetings -p 'test_*.py' -v
```

This executes only AST-extracted renderers with mocked queues and sanitized
fixtures. It imports no production entrypoints and sends nothing. To exercise
exact installed/candidate sources, set `MSP_GREETING_SOURCE_DIR` to a directory
containing `sig013-live.py`, `sig032-workflow.py` and `review-worker.py`.
The old sources must fail the greeting checks; the new ones must pass.

## Follow-up audit

See [GROUP_GREETING_AUDIT_20261203.md](../../docs/communication/GROUP_GREETING_AUDIT_20261203.md).
The audit additionally updates the descriptive WB runtime policy and read-only
diagnostic (`review-policy.json.patch`, `review-verifier.py.patch`), pinned in
`audit-source-hashes.json`. Six diagnostic regressions supplement the nine
renderer tests. To test the exact installed diagnostic helpers without its
Google-reading main, set `MSP_GREETING_DIAGNOSTIC_SOURCE` to verify_installation.py.

The private `greeting-20261203.json` diagnostic overlay must be generated from
the unchanged installation/repair chain and actual preserved pre-upgrade SQLite
receipts, never from examples. It contains exact old/new SHA values and the
known historical day+message_id+count+text-SHA, not a generic old-text exception.
It is not a new sender or permission to replay any delivery. Missing overlay or
base-hash drift must fail validation. Do not copy private receipt identifiers
or workbook locators to GitHub. Preserve the installation/repair originals.

## Installation contract

1. Verify the three pinned source SHA-256 values in `changes.py`. Apply `transform`
   in memory; compile the output and compare it with the reviewed minimal diff.
   Drift or multiple matches must stop installation.
2. Back up exact code and deployment manifests; back up the existing SQLite
   journals via the online backup API, retaining sent/uncertain states.
3. Wait for in-flight work to finish. Stop only the SIG-032 manager cooperatively
   at its existing unit boundary. Do not start a WB collection or analysis run.
4. Install only the three code diffs and update the existing review-worker text
   assertion (`Стас, привет.` -> `Привет!`). Preserve all saved outbox bodies.
5. Update the SIG-032 workflow hash in its release manifest. Apply the two pinned
   `ACTIVATION_CHANGES` to the plugin factory names (no business logic change).
   Rebind each existing plugin with `hermes plugins disable NAME` followed by
   `hermes plugins enable NAME`; a plain reload may report success without
   rebinding a factory already present in the live adapter's qualname cache.
   Never restart Gateway or create another receiver for this text-only change.
   Verify one SIG-013 handler/pump and one SIG-032 handler, their current hashes,
   then start the same SIG-032 manager unit and verify its matching digest.
   The WB oneshot reads the new file at its next existing timer execution.
6. Run the nine template regressions on the installed sources, existing isolated
   SIG-013 tests, the isolated 216-test SIG-032 suite and 38 review-worker tests.
   Keep actual test counts and failures, not an assumed total.
7. Verify retained database rows, history and protected sent/uncertain states.
   Record activation and test evidence locally; do not commit private journals,
   source snapshots, workbook locators or Telegram receipts.

No replay or test Telegram post is part of installation. A source hash and a
loaded handler are not proof of a later live Telegram delivery. Publishing this
PR is separate from main merge and live deployment.
