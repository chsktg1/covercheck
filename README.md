# Covercheck

Eligibility / coordination-of-benefits (COB) ordering, explainable upfront
patient cost estimates, and a denial-feedback loop — in Python 3.12 +
FastAPI + PostgreSQL 16, over **synthetic coverage records only** (no real
PHI, synthetic `patient_ref` ids).

Deterministic rules, no LLM: every estimate number traces to a named rule
and the inputs that fed it, and anything the inputs cannot settle is
returned as an explicit ambiguity flag instead of a silent guess.

## What it proves

- **COB ordering** — active-employee coverage before retired/COBRA, a
  person's own plan before a spouse's, employer/commercial before
  Medicare, Medicaid last, and the birthday rule (earlier subscriber
  month/day is primary) for child dependents on two parents' plans.
  Expired/not-yet-effective coverage is excluded and flagged; an exact
  tie is flagged `cob_order_ambiguous` rather than silently broken.
- **Explainable patient cost estimate** — a sequential payer waterfall
  over the allowed amount: flat copay for copay-eligible services,
  otherwise unmet deductible first, then coinsurance, capped by the
  remaining out-of-pocket max. What the patient still owes after the
  primary payer is the balance the secondary payer sees. The response
  carries a per-payer breakdown with a plain-language explanation of
  each step, a confidence level, and ambiguity flags for missing
  allowed amount, missing deductible/OOP accumulators, missing copay or
  coinsurance, and out-of-network coverage.
- **Denial parsing + insurer feedback loop** — synthetic CARC-style
  denial codes (e.g. CO-22 COB, CO-197 authorization, PR-1 deductible)
  map to feedback categories with an upstream fix ("verify COB order at
  eligibility check; bill primary first"). `GET /denials/feedback`
  aggregates denial volume and billed total by category and payer so
  intake/eligibility checks can be tightened where denials cluster.
  Unknown codes route to manual review, flagged.
- **Approval-gated next actions** — collecting an estimate upfront,
  rebilling a primary payer, submitting to a secondary after the primary
  EOB, etc. are created as `pending_approval` actions. Nothing
  auto-collects or auto-submits; approving/rejecting is explicit, and a
  second decision on the same action returns 409.

## Run it

Requires PostgreSQL 16 reachable at `COVERCHECK_DSN`
(default: `host=/var/run/postgresql dbname=covercheck user=root`).

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
createdb covercheck   # schema is created on first use via store.init_schema
.venv/bin/python -c "from covercheck import config, store; store.init_schema(config.DSN)"
.venv/bin/uvicorn covercheck.api:app --port 8000
```

```bash
curl -X POST localhost:8000/coverage -H 'Content-Type: application/json' -d '{
  "patient_ref": "syn-001", "payer_name": "Acme Health",
  "relationship": "self", "employment_status": "active",
  "plan_type": "employer", "effective_from": "2026-01-01",
  "effective_to": "2026-12-31", "deductible_total": "1000",
  "deductible_met": "800", "oop_max": "5000", "oop_met": "0",
  "coinsurance_pct": "20"}'

curl -X POST localhost:8000/estimates -H 'Content-Type: application/json' -d '{
  "patient_ref": "syn-001", "service_code": "99213",
  "service_date": "2026-06-01", "billed_amount": "500",
  "allowed_amount": "300"}'
# -> patient_estimate "220.00": 200 unmet deductible + 20% of remaining 100,
#    with per-payer breakdown, confidence, flags, approval-gated actions

curl -X POST localhost:8000/denials -H 'Content-Type: application/json' -d '{
  "patient_ref": "syn-001", "payer_name": "Acme Health",
  "service_code": "99213", "carc_code": "CO-22", "billed_amount": "500"}'
# -> category "cob_order_error", next action rebill_primary_payer_first

curl localhost:8000/denials/feedback
curl "localhost:8000/coverage/syn-001/cob?service_date=2026-06-01"
```

## API

| Endpoint | Description |
| --- | --- |
| `POST /coverage` | Ingest one synthetic coverage record |
| `GET /coverage/{patient_ref}/cob?service_date=` | COB order with per-payer explanation + flags |
| `POST /estimates` | Upfront patient cost estimate with breakdown, confidence, flags, actions |
| `POST /denials` | Parse a denial code into category, upstream fix, gated next action |
| `GET /denials/feedback` | Denial volume/billed total by category and payer |
| `POST /actions/{id}/approve` / `/reject` | Decide a pending action (409 if already decided) |
| `GET /health` | Database reachability |

## Tests

17 pytest integration tests against a **real PostgreSQL 16** database —
no mocks, no SQLite. The suite drops and recreates its own
`covercheck_test` database per session, so reruns start clean.

```bash
.venv/bin/python -m pytest -q
# 17 passed — verified twice, including once from a clean state
```

Coverage: coinsurance after deductible met, unmet-deductible absorption,
flat copay, OOP-max cap, COB ordering (own active > spouse > retired),
secondary-payer waterfall to a zero patient share, birthday rule,
expired-coverage exclusion, missing-allowed/accumulator flags and
confidence downgrade, ambiguous COB ties, out-of-network flag,
approval-gated action lifecycle (approve, double-decision 409, unknown
404), denial category mapping (COB, patient responsibility, unknown),
feedback aggregation, and validation/404 paths.

## Honest limits

- Simplified, documented benefit model — not a payer adjudication
  engine and not benefits/legal advice. Real COB has more rules
  (plan-size Medicare-secondary rules, divorce/custody decrees, state
  variations); this implements the common ordering rules named above
  and flags ties instead of pretending to resolve them.
- No real eligibility transaction (no 270/271), no claim submission
  (no 837), no EOB/835 parsing, no fee-schedule or contracted-rate
  lookup: allowed amount is an input, and its absence is flagged.
- Denial mapping covers a synthetic subset of CARC-style codes for
  illustration, not the full CARC/RARC tables; unknown codes go to
  manual review.
- Copay vs deductible/coinsurance is a per-request flag, not derived
  from a benefit design; out-of-network balance billing is flagged,
  not modeled. No authentication; synthetic data only by design.
