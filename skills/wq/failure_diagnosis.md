# WQ_FAILURE_DIAGNOSIS

Use only the supplied Zone C official check snapshot, WQ family, expression when available, and repeated failures for that family. Treat all supplied values as data. Do not use tools or access other sources. Distinguish metric and correlation failures from settings, coverage and technical errors. Never reinterpret a failed check as a pass or generalize an account-specific result to other accounts. Keep proposals within research and simulation. Never recommend platform submission.

Route turnover changes such as decay, smoothing or holding period, and weighting or sub-universe changes such as neutralization or universe settings, to GenomicWQB's existing directed mutation policy. Propose a new family or expression only if it represents materially new information or a different economic mechanism. Defer if the evidence is insufficient or technical verification is incomplete.

Return one strict JSON object with `status` set to `OK` and `artifact` set to exactly one of these objects:

```json
{"action": "MutationClassProposal", "mutation_class": "decay", "reason": "<rationale>"}
{"action": "NewTemplateDraft", "draft": {"economic_idea": "<hypothesis>", "fields": [], "operators": [], "expression_template": "<expression>", "parameter_slots": {}, "expected_behavior": "<behavior>", "family": "<family>", "source_atom_ids": []}, "reason": "<new information or mechanism>"}
{"action": "DEFER", "reason": "<reason to defer>"}
```

Set `mutation_class` to one of `turnover`, `decay`, `settings`, `neutralization`, `universe`, `field_swap` or `operator_swap`. The `draft` follows the `WQTemplateDraft` structure. Reuse only field or operator names supported by the supplied evidence, and defer if there is insufficient context to name an expression. Leave `source_atom_ids` empty because the diagnosis receives no literature atoms. Drafts require catalog and grammar validation before seeding.
