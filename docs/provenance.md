# Attempt provenance (gateway metadata)

What the inference gateway records per request, additively, in `requests.jsonl` under `provenance`
and in `summarize()` under `configurations`. This is **not** the canonical run manifest.

## Vocabulary

| Value | Meaning |
|---|---|
| `"unrequested"` | The caller did not send the knob. The provider default applied; the effective value is unknown. |
| `"unknown"` | The provider did not report it (or reported a value outside the fixed enum). |
| `null` (`reasoning_tokens`, `pricing_id`, `provenance`) | Not observable / not applicable. `provenance: null` means the request never passed validation (denied early). |

## Per-request row (`provenance`, version 1)

- `model_configured`: upstream model id from the operator's model map (the client alias is in `model_requested`; the provider-reported id is in `model_upstream`).
- `settings` includes `temperature_milli`, `top_p_milli`, `reasoning_effort`, `thinking_type`, `thinking_budget_tokens` and `service_tier_requested`. Formal denials and Claude token-count requests can carry the registered configuration for attribution.
- `service_tier_requested` is always `"unrequested"`: `service_tier` is not in the request allowlist and stays rejected (`request_key`). No fast/priority mode can be selected through the gateway.
- `service_tier_effective`: **provider-reported** tier, not a verified effective compute class (a value such as `auto` can be echoed back). One of (`standard`, `priority`, `batch`, `default`, `auto`, `flex`, `scale`), else `"unknown"`. The latest report wins; a later unrecognised value resets it to `"unknown"` instead of leaving an earlier tier standing. A tier reported early in a stream and never repeated stays.
- `reasoning_tokens`: provider-reported `*_tokens_details.reasoning_tokens`, else `null` (never `0` by assumption). Anthropic does not report it.
- `usage_complete`: the provider's terminal usage (input and output counts) was seen; false for partial streams.
- `cost_basis`: `metered_usage_estimate` (provider-reported usage x operator rates), `reservation_upper_bound` (usage missing or accounting blocked; the reserve was charged), `reservation_settlement_unconfirmed` (the ledger write failed, so the reserve is assumed but not proved), `not_charged` (refused before a permit, including budget/rate denials after validation), or `unpriced` (no prices, or the model has none).
- `ledger_settlement`: `confirmed`, `unconfirmed` (release raised), or `no_permit`.
- `ledger_debit_observed_micro_usd`: the attempt's total debit when this request settled (null unless settlement was confirmed). It **includes other in-flight reservations**, so it is neither this request's nor the attempt's actual spend.
- `pricing_id`: 16-hex content hash of upstream + model + rates; `rates_micro_usd_per_mtok`: that model's integer rates. `pricing_source` / `pricing_as_of`: optional operator labels (see below), else `"unknown"`.

Costs use the basis recorded for each request. Compare metered estimates and reserved upper bounds separately when auditing spend.

## Optional config (validated, backwards compatible)

Per upstream, only alongside `pricing`: `pricing_source` (label `[A-Za-z0-9._-]{1,64}`, no URLs/free text) and `pricing_as_of` (`YYYY-MM-DD`). Absent means `"unknown"`; existing configs load unchanged.

## Summary

`summarize()[attempt]["configurations"]` groups requests by model, effort/thinking settings, effective tier and pricing identity (source/date included). A mid-attempt change of model or effort therefore stays a separate row; the older attempt totals are unchanged.

Each group separates known from unknown instead of summing over gaps:
- `cost_micro_usd` and `reasoning_tokens` are **null unless every request in the group has the value**. Partial evidence stays in `cost_known_subtotal_micro_usd`, `reasoning_tokens_observed_subtotal` and the `*_known/unknown/reported/unreported_requests` counts; `cost_complete` / `reasoning_complete` are the booleans. A reported zero is a known zero, and a request refused before a permit counts as a known zero cost.
- `usage_complete_requests` / `usage_incomplete_requests` and `cost_bases` counts say how each cost was obtained. `cost_complete` means every request has an accounting amount; those amounts can include reservation bounds or unconfirmed settlement, so it does not mean every request was metered.

The attempt summary includes the first and last request times, unattributed request count and highest observed debit. With a final ledger, `ledger_spend_micro_usd` gives the safety debit, including uncertain charges. The separate `metered_spent` counter in the ledger supplies the spend-cap scoring decision. Provider billing is the source for invoice reconciliation.

## Never recorded

Prompts, system text, tool names/arguments, `reasoning.summary`, arbitrary strings, keys, endpoints, headers. Log scrubbing of configured secrets still applies to every row.

## Known limits

- The attempt-level `cost_micro_usd` keeps its older rule (sum of priced rows) and does not flag mixed known/unknown rows; use the per-configuration fields.
- Pricing source and date are operator-declared labels, not evidence; unlabeled means `"unknown"`.
- Authenticated formal pre-permit denials use the registered configuration and have known zero cost. Suppression preserves their configuration and count. Rows without attributable settings can still lack provenance.
- `reasoning_tokens` depends on the provider reporting it; Anthropic does not.
- If the ledger write fails, the cost is the reserve and is labelled unconfirmed; whether the debit landed is not proved.
- Metered estimates are not invoices, and no reconciliation with provider billing exists.
- Corrupt or out-of-range timestamps yield `null` UTC dates; valid accounting rows remain summarizable.

## Relationship to study records

The canonical `RunManifest` now carries this summary, its configuration groups and completeness
fields. A registered study binds it to the build receipt, frozen configuration and evaluator
artifacts; see the [run-record contract](harness/run-records.md). That integration remains
under verification. Request-level evidence still cannot reveal undocumented provider-side
effort or every internal harness setting. Authoritative pricing snapshots and invoice
reconciliation remain separate work; metered estimates are not bills.
