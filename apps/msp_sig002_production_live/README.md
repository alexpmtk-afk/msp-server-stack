# Installed SIG-002 production workflow source

This is the reviewed source snapshot of the existing deployed workflow, not a second worker or installer. Wood is table-only by the owner's 2026-12-02 decision: no verified contacts yet, no substituted metal/sewing staff, no contact hold by itself. Existing sewing/metal correspondence, reminders, arrival checks and retained delivery history are unchanged. Deployment locations and external configuration are documented in docs/data-sources/PRODUCTION_CATALOGS.md. Do not execute run/CLI commands against default production paths during tests.

The runtime resolves sibling deployment directories `production-correspondence`, `signal-registry`, and `sig002-production-v2-20261106`. Their necessary source dependencies are included without databases, credentials, settings, source rows or delivery receipts. The canonical evaluator is apps/msp_signal_notify/production_advice.py; deployment copies it to the existing V2 evaluator location. The existing price-buttons dependency is the yes-only implementation; No and silence never call MCP.

Offline verification: `python3 -m unittest discover -s apps/msp_sig002_production_live -p 'test_*.py' -q`. All outbound adapters are synthetic/mocked; this does not prove a future real signal or calendar run.
