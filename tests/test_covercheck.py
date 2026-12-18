import uuid


def ref():
    return f"syn-{uuid.uuid4().hex[:10]}"


def add_coverage(client, patient, payer, **kw):
    body = {
        "patient_ref": patient, "payer_name": payer,
        "effective_from": "2026-01-01", "effective_to": "2026-12-31",
        "deductible_total": "1000", "deductible_met": "1000",
        "oop_max": "5000", "oop_met": "0", "coinsurance_pct": "20",
    }
    body.update(kw)
    r = client.post("/coverage", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def estimate(client, patient, **kw):
    body = {"patient_ref": patient, "service_code": "99213",
            "service_date": "2026-06-01", "billed_amount": "500",
            "allowed_amount": "300"}
    body.update(kw)
    r = client.post("/estimates", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_single_payer_coinsurance_after_deductible_met(client):
    p = ref()
    add_coverage(client, p, "Acme Health")
    est = estimate(client, p)
    # deductible met, 20% of 300 allowed = 60 patient, 240 payer
    assert est["patient_estimate"] == "60.00"
    assert est["confidence"] == "high"
    assert est["breakdown"][0]["payer_pays"] == "240.00"


def test_unmet_deductible_absorbed_first(client):
    p = ref()
    add_coverage(client, p, "Acme Health", deductible_met="800")
    est = estimate(client, p)
    # 200 deductible remaining + 20% of remaining 100 = 220
    assert est["patient_estimate"] == "220.00"


def test_copay_eligible_service_uses_flat_copay(client):
    p = ref()
    add_coverage(client, p, "Acme Health", copay="40", deductible_met="0")
    est = estimate(client, p, copay_eligible=True)
    assert est["patient_estimate"] == "40.00"


def test_oop_max_caps_patient_share(client):
    p = ref()
    add_coverage(client, p, "Acme Health", deductible_met="0",
                 oop_max="5000", oop_met="4950")
    est = estimate(client, p, allowed_amount="1000", billed_amount="1200")
    assert est["patient_estimate"] == "50.00"
    assert "OOP max" in est["breakdown"][0]["explanation"]


def test_cob_own_active_plan_before_spouse_and_retired(client):
    p = ref()
    add_coverage(client, p, "Spouse Plan", relationship="spouse")
    add_coverage(client, p, "Retiree Plan", employment_status="retired")
    add_coverage(client, p, "Own Plan", relationship="self")
    r = client.get(f"/coverage/{p}/cob", params={"service_date": "2026-06-01"})
    assert r.status_code == 200
    order = [c["payer_name"] for c in r.json()["cob_order"]]
    assert order[0] == "Own Plan"
    assert order[-1] == "Retiree Plan"


def test_secondary_payer_waterfall_reduces_patient_share(client):
    p = ref()
    add_coverage(client, p, "Primary", relationship="self")
    add_coverage(client, p, "Secondary", relationship="spouse",
                 deductible_total="0", deductible_met="0",
                 coinsurance_pct="0")
    est = estimate(client, p)
    # Primary leaves 60; secondary covers it fully (0% coinsurance)
    assert est["patient_estimate"] == "0.00"
    assert len(est["breakdown"]) == 2
    assert any(a["action_type"] == "submit_secondary_after_primary_eob"
               for a in est["actions"])


def test_birthday_rule_orders_child_dependents(client):
    p = ref()
    add_coverage(client, p, "Dad Plan", relationship="child",
                 subscriber_birth_month_day="11-20")
    add_coverage(client, p, "Mom Plan", relationship="child",
                 subscriber_birth_month_day="03-05")
    r = client.get(f"/coverage/{p}/cob", params={"service_date": "2026-06-01"})
    order = [c["payer_name"] for c in r.json()["cob_order"]]
    assert order == ["Mom Plan", "Dad Plan"]


def test_expired_coverage_excluded_and_flagged(client):
    p = ref()
    add_coverage(client, p, "Old Plan", effective_from="2025-01-01",
                 effective_to="2025-12-31")
    est = estimate(client, p)
    assert "coverage_expired_on_service_date:Old Plan" in est["ambiguity_flags"]
    assert "self_pay_no_coverage" in est["ambiguity_flags"]
    assert est["patient_estimate"] == "300.00"  # allowed, self-pay


def test_missing_allowed_amount_flagged_low_confidence(client):
    p = ref()
    add_coverage(client, p, "Acme Health", deductible_met=None,
                 oop_max=None)
    est = estimate(client, p, allowed_amount=None)
    assert "allowed_amount_missing_used_billed" in est["ambiguity_flags"]
    assert any(f.startswith("deductible_met_missing") for f in est["ambiguity_flags"])
    assert est["confidence"] in ("medium", "low")


def test_cob_tie_is_flagged_ambiguous_not_silently_broken(client):
    p = ref()
    add_coverage(client, p, "Plan A")
    add_coverage(client, p, "Plan B")
    r = client.get(f"/coverage/{p}/cob", params={"service_date": "2026-06-01"})
    flags = r.json()["ambiguity_flags"]
    assert any(f.startswith("cob_order_ambiguous") for f in flags)


def test_out_of_network_flagged(client):
    p = ref()
    add_coverage(client, p, "Acme Health", in_network=False)
    est = estimate(client, p)
    assert "out_of_network:Acme Health" in est["ambiguity_flags"]


def test_estimate_actions_are_approval_gated(client):
    p = ref()
    add_coverage(client, p, "Acme Health")
    est = estimate(client, p)
    collect = [a for a in est["actions"]
               if a["action_type"] == "collect_patient_estimate_upfront"]
    assert collect and collect[0]["status"] == "pending_approval"
    aid = collect[0]["id"]
    r = client.post(f"/actions/{aid}/approve")
    assert r.status_code == 200 and r.json()["status"] == "approved"
    # second decision conflicts
    assert client.post(f"/actions/{aid}/reject").status_code == 409
    assert client.post("/actions/99999999/approve").status_code == 404


def test_denial_cob_code_maps_to_feedback_category(client):
    r = client.post("/denials", json={
        "patient_ref": ref(), "payer_name": "Acme Health",
        "service_code": "99213", "carc_code": "co-22",
        "billed_amount": "500"})
    assert r.status_code == 201
    body = r.json()
    assert body["category"] == "cob_order_error"
    assert body["action"]["action_type"] == "rebill_primary_payer_first"
    assert body["action"]["status"] == "pending_approval"
    assert "COB" in body["upstream_fix"]


def test_denial_patient_responsibility_and_unknown_code(client):
    r = client.post("/denials", json={
        "patient_ref": ref(), "payer_name": "Acme Health",
        "service_code": "99213", "carc_code": "PR-1"})
    assert r.json()["category"] == "patient_responsibility"
    r = client.post("/denials", json={
        "patient_ref": ref(), "payer_name": "Acme Health",
        "service_code": "99213", "carc_code": "XX-999"})
    body = r.json()
    assert body["category"] == "unknown"
    assert body["action"]["action_type"] == "manual_denial_review"
    assert body["ambiguity_flags"]


def test_denial_feedback_loop_aggregates(client):
    payer = f"Payer-{uuid.uuid4().hex[:6]}"
    for code in ("CO-22", "CO-22", "CO-197"):
        client.post("/denials", json={
            "patient_ref": ref(), "payer_name": payer,
            "service_code": "99213", "carc_code": code,
            "billed_amount": "100"})
    rows = client.get("/denials/feedback").json()["feedback"]
    mine = {r["category"]: r for r in rows if r["payer_name"] == payer}
    assert mine["cob_order_error"]["denial_count"] == 2
    assert mine["authorization"]["denial_count"] == 1
    assert mine["cob_order_error"]["billed_total"] == "200.00"


def test_no_coverage_404_and_validation(client):
    assert client.get(f"/coverage/{ref()}/cob",
                      params={"service_date": "2026-06-01"}).status_code == 404
    r = client.post("/estimates", json={
        "patient_ref": ref(), "service_code": "99213",
        "service_date": "2026-06-01", "billed_amount": "-5"})
    assert r.status_code == 422
