# Aivela V3 — website/README claims status

This round makes **no new public capability claims**. The V3 guide (WP7) target copy — "Think out loud. Watch it happen.", "边表达想法，边推进工作", real voice collaboration, real Excel/Word, real multi-domain browser, parallel independent tasks — is **not** published on the website or READMEs because the corresponding acceptance scenarios are partial or not_run with no real-device evidence yet (see `docs/v3/acceptance-matrix.md`).

Existing published claims remain governed by `docs/website-claims.md` (V2.2). New code in this round is backend/component work and does not change the site.

Allowed internal/development wording (docs only, clearly marked as development):
- “V3 continuous voice pipeline foundation with deterministic replay tests”
- “V3 live coordinator with schema-validated intents, trusted revision checks and negated-command tests”
- “V3 context projection/reference resolver and dispatch-fence tests (mock driver)”

Not allowed anywhere public until real acceptance passes:
- “real-time voice collaboration verified on real devices”
- “works in Excel/Word” or “reads formulas in Office”
- “browser automation on authorized real websites”
- “runs independent tasks in parallel” (production queue is still serialized)
- any claim of zero screenshots for all tasks or better performance than Skydive

Promotion of WP7 copy should happen only after V301–V317 relevant rows are `pass` with real run evidence and the dual-repo website claims are updated together.
