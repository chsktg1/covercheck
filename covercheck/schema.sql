CREATE TABLE IF NOT EXISTS coverage_records (
    id BIGSERIAL PRIMARY KEY,
    patient_ref TEXT NOT NULL,
    payer_name TEXT NOT NULL,
    relationship TEXT NOT NULL,
    employment_status TEXT NOT NULL,
    plan_type TEXT NOT NULL,
    subscriber_birth_month_day TEXT,
    effective_from DATE,
    effective_to DATE,
    in_network BOOLEAN NOT NULL DEFAULT TRUE,
    deductible_total NUMERIC(12,2),
    deductible_met NUMERIC(12,2),
    oop_max NUMERIC(12,2),
    oop_met NUMERIC(12,2),
    copay NUMERIC(12,2),
    coinsurance_pct NUMERIC(5,2),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS coverage_patient_idx ON coverage_records(patient_ref);

CREATE TABLE IF NOT EXISTS estimates (
    id BIGSERIAL PRIMARY KEY,
    patient_ref TEXT NOT NULL,
    service_code TEXT NOT NULL,
    service_date DATE NOT NULL,
    billed_amount NUMERIC(12,2) NOT NULL,
    allowed_amount NUMERIC(12,2),
    patient_estimate NUMERIC(12,2) NOT NULL,
    confidence TEXT NOT NULL,
    cob_order JSONB NOT NULL,
    breakdown JSONB NOT NULL,
    ambiguity_flags JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS denials (
    id BIGSERIAL PRIMARY KEY,
    patient_ref TEXT NOT NULL,
    payer_name TEXT NOT NULL,
    service_code TEXT NOT NULL,
    carc_code TEXT NOT NULL,
    rarc_code TEXT,
    billed_amount NUMERIC(12,2),
    category TEXT NOT NULL,
    explanation TEXT NOT NULL,
    upstream_fix TEXT NOT NULL,
    ambiguity_flags JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS actions (
    id BIGSERIAL PRIMARY KEY,
    source_type TEXT NOT NULL,
    source_id BIGINT NOT NULL,
    action_type TEXT NOT NULL,
    detail TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_approval',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at TIMESTAMPTZ
);
