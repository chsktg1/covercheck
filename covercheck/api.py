from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import config, engine, store

app = FastAPI(title="covercheck")


def _conn():
    return store.connect(config.DSN)


def _clean(row: dict) -> dict:
    out = {}
    for k, v in row.items():
        out[k] = str(v) if isinstance(v, (Decimal, date)) else v
    return out


class CoverageIn(BaseModel):
    patient_ref: str = Field(min_length=1)  # synthetic id only, never PHI
    payer_name: str = Field(min_length=1)
    relationship: str = "self"            # self|spouse|child|other
    employment_status: str = "active"     # active|retired|cobra|none|unknown
    plan_type: str = "employer"           # employer|commercial|medicare|medicaid|other
    subscriber_birth_month_day: Optional[str] = None  # "MM-DD", birthday rule
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    in_network: bool = True
    deductible_total: Optional[Decimal] = None
    deductible_met: Optional[Decimal] = None
    oop_max: Optional[Decimal] = None
    oop_met: Optional[Decimal] = None
    copay: Optional[Decimal] = None
    coinsurance_pct: Optional[Decimal] = None


class EstimateIn(BaseModel):
    patient_ref: str
    service_code: str
    service_date: date
    billed_amount: Decimal = Field(gt=0)
    allowed_amount: Optional[Decimal] = Field(default=None, gt=0)
    copay_eligible: bool = False


class DenialIn(BaseModel):
    patient_ref: str
    payer_name: str
    service_code: str
    carc_code: str
    rarc_code: Optional[str] = None
    billed_amount: Optional[Decimal] = None


@app.get("/health")
def health():
    with _conn() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/coverage", status_code=201)
def create_coverage(body: CoverageIn):
    with _conn() as conn:
        row = store.add_coverage(conn, body.model_dump())
    return _clean(row)


@app.get("/coverage/{patient_ref}/cob")
def cob_order(patient_ref: str, service_date: date):
    with _conn() as conn:
        records = store.coverage_for(conn, patient_ref)
    if not records:
        raise HTTPException(404, "no coverage records for patient_ref")
    ordered, flags = engine.order_coverage(records, service_date)
    return {
        "patient_ref": patient_ref,
        "service_date": str(service_date),
        "cob_order": [
            {"rank": i, "payer_name": r["payer_name"],
             "explanation": engine.cob_explanation(r, i)}
            for i, r in enumerate(ordered, start=1)
        ],
        "ambiguity_flags": flags,
    }


@app.post("/estimates", status_code=201)
def create_estimate(body: EstimateIn):
    with _conn() as conn:
        records = store.coverage_for(conn, body.patient_ref)
        ordered, cob_flags = engine.order_coverage(records, body.service_date)
        patient_estimate, breakdown, est_flags, confidence = (
            engine.estimate_patient_cost(
                ordered, body.billed_amount, body.allowed_amount,
                body.copay_eligible))
        flags = cob_flags + [f for f in est_flags if f not in cob_flags]
        cob = [{"rank": i, "payer_name": r["payer_name"],
                "explanation": engine.cob_explanation(r, i)}
               for i, r in enumerate(ordered, start=1)]
        row = store.add_estimate(conn, {
            "patient_ref": body.patient_ref,
            "service_code": body.service_code,
            "service_date": body.service_date,
            "billed_amount": body.billed_amount,
            "allowed_amount": body.allowed_amount,
            "patient_estimate": patient_estimate,
            "confidence": confidence,
            "cob_order": cob,
            "breakdown": breakdown,
            "ambiguity_flags": flags,
        })
        # Approval-gated next steps: nothing is collected or submitted
        # automatically.
        actions = []
        if flags:
            actions.append(store.add_action(
                conn, "estimate", row["id"], "verify_coverage_before_collecting",
                f"Estimate has ambiguity flags: {', '.join(flags)}"))
        if patient_estimate > 0:
            actions.append(store.add_action(
                conn, "estimate", row["id"], "collect_patient_estimate_upfront",
                f"Collect estimated patient responsibility {patient_estimate}"))
        if len(ordered) > 1:
            actions.append(store.add_action(
                conn, "estimate", row["id"], "submit_secondary_after_primary_eob",
                "Bill secondary payer only after primary EOB posts"))
    return {
        "estimate_id": row["id"],
        "patient_ref": body.patient_ref,
        "service_code": body.service_code,
        "patient_estimate": str(patient_estimate),
        "confidence": confidence,
        "cob_order": cob,
        "breakdown": breakdown,
        "ambiguity_flags": flags,
        "actions": [_clean(a) for a in actions],
    }


@app.post("/denials", status_code=201)
def create_denial(body: DenialIn):
    parsed = engine.parse_denial(body.carc_code)
    with _conn() as conn:
        row = store.add_denial(conn, {
            **body.model_dump(),
            "carc_code": body.carc_code.strip().upper(),
            "category": parsed["category"],
            "explanation": parsed["explanation"],
            "upstream_fix": parsed["upstream_fix"],
            "ambiguity_flags": parsed["ambiguity_flags"],
        })
        action = store.add_action(
            conn, "denial", row["id"], parsed["next_action"],
            f"{parsed['category']}: {parsed['explanation']}")
    return {
        "denial_id": row["id"],
        "category": parsed["category"],
        "explanation": parsed["explanation"],
        "upstream_fix": parsed["upstream_fix"],
        "ambiguity_flags": parsed["ambiguity_flags"],
        "action": _clean(action),
    }


@app.get("/denials/feedback")
def denial_feedback():
    """Insurer feedback loop: denial volume by category/payer with the
    upstream fix each category points at, so intake/eligibility checks
    can be tightened where denials actually cluster."""
    with _conn() as conn:
        rows = store.denial_feedback(conn)
    return {"feedback": [_clean(r) for r in rows]}


@app.post("/actions/{action_id}/approve")
def approve_action(action_id: int):
    return _decide(action_id, "approved")


@app.post("/actions/{action_id}/reject")
def reject_action(action_id: int):
    return _decide(action_id, "rejected")


def _decide(action_id: int, decision: str):
    with _conn() as conn:
        row = store.decide_action(conn, action_id, decision)
        if row is None:
            existing = store.get_action(conn, action_id)
            if existing is None:
                raise HTTPException(404, "action not found")
            raise HTTPException(
                409, f"action already decided: {existing['status']}")
    return _clean(row)
