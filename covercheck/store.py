from __future__ import annotations

import json
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

SCHEMA = Path(__file__).with_name("schema.sql").read_text()


def connect(dsn: str):
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


def init_schema(dsn: str) -> None:
    with connect(dsn) as conn:
        conn.execute(SCHEMA)


def add_coverage(conn, rec: dict) -> dict:
    row = conn.execute(
        """INSERT INTO coverage_records
           (patient_ref, payer_name, relationship, employment_status,
            plan_type, subscriber_birth_month_day, effective_from,
            effective_to, in_network, deductible_total, deductible_met,
            oop_max, oop_met, copay, coinsurance_pct)
           VALUES (%(patient_ref)s,%(payer_name)s,%(relationship)s,
                   %(employment_status)s,%(plan_type)s,
                   %(subscriber_birth_month_day)s,%(effective_from)s,
                   %(effective_to)s,%(in_network)s,%(deductible_total)s,
                   %(deductible_met)s,%(oop_max)s,%(oop_met)s,%(copay)s,
                   %(coinsurance_pct)s)
           RETURNING *""",
        rec,
    ).fetchone()
    return row


def coverage_for(conn, patient_ref: str) -> list[dict]:
    return conn.execute(
        "SELECT * FROM coverage_records WHERE patient_ref=%s ORDER BY id",
        (patient_ref,),
    ).fetchall()


def add_estimate(conn, est: dict) -> dict:
    return conn.execute(
        """INSERT INTO estimates
           (patient_ref, service_code, service_date, billed_amount,
            allowed_amount, patient_estimate, confidence, cob_order,
            breakdown, ambiguity_flags)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (est["patient_ref"], est["service_code"], est["service_date"],
         est["billed_amount"], est["allowed_amount"], est["patient_estimate"],
         est["confidence"], json.dumps(est["cob_order"]),
         json.dumps(est["breakdown"]), json.dumps(est["ambiguity_flags"])),
    ).fetchone()


def add_denial(conn, denial: dict) -> dict:
    return conn.execute(
        """INSERT INTO denials
           (patient_ref, payer_name, service_code, carc_code, rarc_code,
            billed_amount, category, explanation, upstream_fix,
            ambiguity_flags)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (denial["patient_ref"], denial["payer_name"], denial["service_code"],
         denial["carc_code"], denial.get("rarc_code"),
         denial.get("billed_amount"), denial["category"],
         denial["explanation"], denial["upstream_fix"],
         json.dumps(denial["ambiguity_flags"])),
    ).fetchone()


def add_action(conn, source_type: str, source_id: int, action_type: str,
               detail: str) -> dict:
    return conn.execute(
        """INSERT INTO actions (source_type, source_id, action_type, detail)
           VALUES (%s,%s,%s,%s) RETURNING *""",
        (source_type, source_id, action_type, detail),
    ).fetchone()


def decide_action(conn, action_id: int, decision: str) -> dict | None:
    # Only a pending action can be decided; a second decision is a no-op
    # that returns None so the API can answer 409.
    return conn.execute(
        """UPDATE actions SET status=%s, decided_at=now()
           WHERE id=%s AND status='pending_approval' RETURNING *""",
        (decision, action_id),
    ).fetchone()


def get_action(conn, action_id: int) -> dict | None:
    return conn.execute(
        "SELECT * FROM actions WHERE id=%s", (action_id,)).fetchone()


def denial_feedback(conn) -> list[dict]:
    return conn.execute(
        """SELECT category, payer_name, COUNT(*) AS denial_count,
                  COALESCE(SUM(billed_amount),0) AS billed_total,
                  MIN(upstream_fix) AS upstream_fix
           FROM denials GROUP BY category, payer_name
           ORDER BY denial_count DESC, category, payer_name"""
    ).fetchall()
