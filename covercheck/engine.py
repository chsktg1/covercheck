"""Deterministic COB ordering, cost estimation, and denial parsing.

Simplified, explainable rules over synthetic data. This is not a payer
adjudication engine, not legal/benefits advice, and uses no LLM: every
number below can be traced to a named rule and the inputs that fed it.
No real PHI is accepted by design -- callers use synthetic patient_refs.
"""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------- COB order
# Lower score pays earlier. Rules, in priority order:
#  1. Active-employee coverage before retired/COBRA coverage.
#  2. A person's own plan (self) before a spouse's plan; a parent's plan
#     for a child dependent is ordered by the birthday rule (below).
#  3. Employer/commercial before Medicare/Medicaid in this simplified
#     model; Medicaid is payer of last resort.
#  4. Child dependents on two parents' plans: the parent whose birthday
#     (month/day) falls earlier in the year is primary (birthday rule).
_EMPLOYMENT_RANK = {"active": 0, "retired": 2, "cobra": 2, "none": 1, "unknown": 1}
_RELATIONSHIP_RANK = {"self": 0, "spouse": 1, "child": 1, "other": 2}
_PLAN_RANK = {"employer": 0, "commercial": 0, "medicare": 1, "medicaid": 3, "other": 1}


def _cob_key(rec: dict):
    return (
        _EMPLOYMENT_RANK.get(rec.get("employment_status", "unknown"), 1),
        _RELATIONSHIP_RANK.get(rec.get("relationship", "other"), 2),
        _PLAN_RANK.get(rec.get("plan_type", "other"), 1),
    )


def order_coverage(records: list[dict], service_date: date):
    """Return (ordered_records, flags). Expired/not-yet-effective records
    are excluded and flagged; exact ties are flagged as ambiguous rather
    than silently broken."""
    flags: list[str] = []
    active = []
    for rec in records:
        start, end = rec.get("effective_from"), rec.get("effective_to")
        if start and service_date < start:
            flags.append(f"coverage_not_yet_effective:{rec['payer_name']}")
            continue
        if end and service_date > end:
            flags.append(f"coverage_expired_on_service_date:{rec['payer_name']}")
            continue
        if not start and not end:
            flags.append(f"coverage_dates_missing:{rec['payer_name']}")
        active.append(rec)

    # Birthday rule only decides between child-dependent records that are
    # otherwise tied; apply it as the final sort key for those.
    def sort_key(rec):
        base = _cob_key(rec)
        birthday = rec.get("subscriber_birth_month_day") or "99-99"
        return base + (birthday if rec.get("relationship") == "child" else "99-99",)

    ordered = sorted(active, key=sort_key)

    for a, b in zip(ordered, ordered[1:]):
        if sort_key(a) == sort_key(b):
            flags.append(
                f"cob_order_ambiguous:{a['payer_name']}|{b['payer_name']}")
        elif (a.get("relationship") == b.get("relationship") == "child"
              and _cob_key(a) == _cob_key(b)
              and not (a.get("subscriber_birth_month_day")
                       and b.get("subscriber_birth_month_day"))):
            flags.append("birthday_rule_missing_subscriber_birthday")

    if len(ordered) > 1:
        flags.append("multiple_payers_cob_applies")
    if not ordered:
        flags.append("no_active_coverage_found")
    return ordered, flags


def cob_explanation(rec: dict, rank: int) -> str:
    role = {1: "primary", 2: "secondary"}.get(rank, f"payer #{rank}")
    return (
        f"{rec['payer_name']} is {role}: relationship={rec.get('relationship')}, "
        f"employment={rec.get('employment_status')}, plan={rec.get('plan_type')}"
        + (f", subscriber birthday {rec['subscriber_birth_month_day']} (birthday rule)"
           if rec.get("relationship") == "child"
           and rec.get("subscriber_birth_month_day") else "")
    )


# ------------------------------------------------------------- cost estimate
def estimate_patient_cost(ordered: list[dict], billed, allowed,
                          copay_eligible: bool):
    """Sequential payer waterfall.

    Model (documented, deliberately simple):
    - Start from the allowed amount; if it is missing, fall back to the
      billed amount and flag the estimate as uncertain.
    - Each payer in COB order looks at the remaining balance. A
      copay-eligible service charges the flat copay instead of
      deductible+coinsurance. Otherwise the patient first absorbs any
      unmet deductible, then coinsurance_pct of what is left.
    - Patient share per payer is capped by remaining out-of-pocket max.
    - What the patient still owes after a payer is the balance the next
      payer sees. The final remainder is the patient estimate.
    Missing accumulator inputs (deductible met, OOP met, coinsurance)
    are treated as zero/unknown and flagged, never guessed silently.
    """
    flags: list[str] = []
    if allowed is None:
        remaining = money(billed)
        flags.append("allowed_amount_missing_used_billed")
    else:
        remaining = money(allowed)
        if money(allowed) > money(billed):
            flags.append("allowed_exceeds_billed")

    breakdown = []
    for idx, rec in enumerate(ordered, start=1):
        payer = rec["payer_name"]
        start_balance = remaining
        steps: list[str] = []
        if not rec.get("in_network", True):
            flags.append(f"out_of_network:{payer}")
            steps.append("out of network: balance-billing risk not modeled")

        if copay_eligible and rec.get("copay") is not None:
            patient_share = min(remaining, money(rec["copay"]))
            steps.append(f"flat copay {money(rec['copay'])} applies")
        else:
            if copay_eligible and rec.get("copay") is None:
                flags.append(f"copay_missing:{payer}")
            if rec.get("deductible_total") is None:
                flags.append(f"deductible_total_missing:{payer}")
                deductible_remaining = Decimal("0.00")
            else:
                if rec.get("deductible_met") is None:
                    flags.append(f"deductible_met_missing_assumed_zero:{payer}")
                met = money(rec.get("deductible_met") or 0)
                deductible_remaining = max(
                    Decimal("0.00"), money(rec["deductible_total"]) - met)
            deductible_applied = min(deductible_remaining, remaining)
            after_deductible = remaining - deductible_applied
            if rec.get("coinsurance_pct") is None:
                flags.append(f"coinsurance_missing_assumed_zero:{payer}")
                pct = Decimal("0")
            else:
                pct = Decimal(str(rec["coinsurance_pct"]))
            coinsurance = money(after_deductible * pct / Decimal("100"))
            patient_share = deductible_applied + coinsurance
            steps.append(
                f"deductible remaining {deductible_remaining}, applied "
                f"{deductible_applied}; coinsurance {pct}% of "
                f"{after_deductible} = {coinsurance}")

        if rec.get("oop_max") is not None:
            if rec.get("oop_met") is None:
                flags.append(f"oop_met_missing_assumed_zero:{payer}")
            oop_remaining = max(Decimal("0.00"),
                                money(rec["oop_max"]) - money(rec.get("oop_met") or 0))
            if patient_share > oop_remaining:
                steps.append(
                    f"patient share capped by remaining OOP max {oop_remaining}")
                patient_share = oop_remaining
        else:
            flags.append(f"oop_max_missing:{payer}")

        patient_share = money(min(patient_share, remaining))
        payer_pays = money(remaining - patient_share)
        breakdown.append({
            "rank": idx,
            "payer_name": payer,
            "balance_in": str(start_balance),
            "payer_pays": str(payer_pays),
            "patient_share_after_payer": str(patient_share),
            "explanation": "; ".join(steps),
        })
        remaining = patient_share
        if remaining == 0:
            break

    if not ordered:
        flags.append("self_pay_no_coverage")
        remaining = money(allowed if allowed is not None else billed)

    hard = [f for f in flags if not f.startswith("multiple_payers")]
    confidence = "high" if not hard else ("medium" if len(hard) <= 2 else "low")
    return money(remaining), breakdown, flags, confidence


# -------------------------------------------------------------- denial parse
# Synthetic mapping of common CARC-style codes to feedback categories.
# Codes are illustrative examples, not a complete CARC/RARC table.
DENIAL_MAP = {
    "CO-4": ("coding", "Procedure code inconsistent with modifier.",
             "Validate modifier rules at charge entry."),
    "CO-11": ("coding", "Diagnosis inconsistent with procedure.",
              "Add diagnosis/procedure consistency check before submission."),
    "CO-16": ("missing_information", "Claim lacks information needed to adjudicate.",
              "Require the missing field at intake/registration."),
    "CO-18": ("duplicate", "Duplicate claim/service.",
              "Dedupe on patient+service+date before resubmission."),
    "CO-22": ("cob_order_error",
              "This care may be covered by another payer per COB.",
              "Verify COB order at eligibility check; bill primary first."),
    "CO-29": ("timely_filing", "Time limit for filing has expired.",
              "Track payer filing deadlines from date of service."),
    "CO-45": ("contractual_adjustment", "Charge exceeds fee schedule/allowed amount.",
              "Load contracted allowed amounts for estimates."),
    "CO-50": ("medical_necessity", "Non-covered: not deemed medically necessary.",
              "Attach documentation / review necessity criteria pre-service."),
    "CO-96": ("non_covered", "Non-covered charge.",
              "Check benefit exclusions during eligibility verification."),
    "CO-97": ("bundled", "Payment included in another service's allowance.",
              "Apply bundling edits before submission."),
    "CO-109": ("eligibility", "Claim not covered by this payer/contractor.",
               "Re-verify payer and plan at registration."),
    "CO-151": ("missing_information", "Payer deems information insufficient.",
               "Capture required documentation fields upstream."),
    "CO-197": ("authorization", "Precertification/authorization absent.",
               "Check auth requirements during scheduling."),
    "PR-1": ("patient_responsibility", "Deductible amount.",
             "Collect deductible estimate upfront; not a payer error."),
    "PR-2": ("patient_responsibility", "Coinsurance amount.",
             "Collect coinsurance estimate upfront; not a payer error."),
    "PR-3": ("patient_responsibility", "Copayment amount.",
             "Collect copay at check-in; not a payer error."),
}

# Category -> approval-gated next action. Nothing auto-submits or
# auto-collects; a human approves every follow-up.
CATEGORY_ACTION = {
    "cob_order_error": "rebill_primary_payer_first",
    "eligibility": "reverify_eligibility_and_rebill",
    "missing_information": "supply_missing_information_and_rebill",
    "coding": "coding_review_then_corrected_claim",
    "medical_necessity": "clinical_documentation_review",
    "timely_filing": "appeal_with_proof_of_timely_filing",
    "duplicate": "confirm_original_claim_status_no_rebill",
    "patient_responsibility": "bill_patient_balance",
    "authorization": "retro_authorization_or_appeal",
    "bundled": "coding_review_bundling",
    "non_covered": "benefit_review_and_patient_notice",
    "contractual_adjustment": "write_off_contractual_adjustment",
    "unknown": "manual_denial_review",
}


def parse_denial(carc_code: str):
    code = carc_code.strip().upper()
    flags: list[str] = []
    if code in DENIAL_MAP:
        category, explanation, upstream_fix = DENIAL_MAP[code]
    else:
        category = "unknown"
        explanation = f"Unrecognized denial code {code}; routed to manual review."
        upstream_fix = "Add this code to the mapping after manual review."
        flags.append(f"unknown_denial_code:{code}")
    return {
        "category": category,
        "explanation": explanation,
        "upstream_fix": upstream_fix,
        "next_action": CATEGORY_ACTION[category],
        "ambiguity_flags": flags,
    }
