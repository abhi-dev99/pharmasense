-- Pharmasense schema (plain PostgreSQL 14+; runs on Aurora and local Postgres).
-- No extensions, no $$ bodies: the migration runner splits on ';'.
-- All ids are TEXT so no driver needs uuid casts. Dates/numerics are CAST() in queries.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS districts (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    state         TEXT NOT NULL,
    centroid_lat  DOUBLE PRECISION,
    centroid_lon  DOUBLE PRECISION,
    population    BIGINT
);
CREATE INDEX IF NOT EXISTS districts_state_idx ON districts (state);

CREATE TABLE IF NOT EXISTS drugs (
    id                    TEXT PRIMARY KEY,
    icmr_key              TEXT UNIQUE NOT NULL,
    name                  TEXT NOT NULL,
    generic_name          TEXT NOT NULL,
    dose_mg               DOUBLE PRECISION,
    formulation_type      TEXT NOT NULL DEFAULT 'other',
    price_inr             DOUBLE PRECISION NOT NULL,
    icmr_diseases         JSONB NOT NULL DEFAULT '[]',
    baseline_per_bed_day  DOUBLE PRECISION NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS hospitals (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    district_id  TEXT NOT NULL REFERENCES districts (id),
    lat          DOUBLE PRECISION,
    lon          DOUBLE PRECISION,
    tier         TEXT NOT NULL DEFAULT 'District',
    bed_count    INT
);
CREATE INDEX IF NOT EXISTS hospitals_district_idx ON hospitals (district_id);

CREATE TABLE IF NOT EXISTS epid_weekly (
    district_id      TEXT NOT NULL REFERENCES districts (id),
    disease          TEXT NOT NULL,
    week_start_date  DATE NOT NULL,
    cases            INT  NOT NULL DEFAULT 0,
    PRIMARY KEY (district_id, disease, week_start_date)
);
CREATE INDEX IF NOT EXISTS epid_weekly_disease_date_idx ON epid_weekly (disease, week_start_date);

CREATE TABLE IF NOT EXISTS inventory (
    hospital_id    TEXT NOT NULL REFERENCES hospitals (id),
    drug_id        TEXT NOT NULL REFERENCES drugs (id),
    stock_units    INT  NOT NULL DEFAULT 0 CHECK (stock_units >= 0),
    reorder_point  INT  NOT NULL DEFAULT 0,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (hospital_id, drug_id)
);

CREATE TABLE IF NOT EXISTS purchase_orders (
    id              TEXT PRIMARY KEY,
    hospital_id     TEXT NOT NULL REFERENCES hospitals (id),
    drug_id         TEXT NOT NULL REFERENCES drugs (id),
    drug_name       TEXT NOT NULL,
    quantity        INT  NOT NULL CHECK (quantity > 0),
    unit_cost_inr   DOUBLE PRECISION NOT NULL,
    total_cost_inr  DOUBLE PRECISION NOT NULL,
    reason          TEXT,
    mode            TEXT NOT NULL CHECK (mode IN ('autonomous', 'oversight', 'manual')),
    status          TEXT NOT NULL CHECK (status IN ('DRAFT', 'PENDING_APPROVAL', 'AUTO_APPROVED', 'APPROVED', 'REJECTED')),
    note            TEXT,
    trigger_source  TEXT NOT NULL DEFAULT 'manual',
    wa_message_id   TEXT,
    created_by      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    actioned_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS po_hospital_idx ON purchase_orders (hospital_id, created_at DESC);

CREATE TABLE IF NOT EXISTS whatsapp_messages (
    wamid        TEXT PRIMARY KEY,
    direction    TEXT NOT NULL CHECK (direction IN ('out', 'in')),
    provider     TEXT NOT NULL,
    peer         TEXT,
    kind         TEXT,
    ref_type     TEXT,
    ref_id       TEXT,
    status       TEXT,
    error        TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS wa_ref_idx ON whatsapp_messages (ref_type, ref_id);

CREATE TABLE IF NOT EXISTS app_users (
    email            TEXT PRIMARY KEY,
    password_hash    TEXT NOT NULL,
    facility         TEXT,
    hospital_id      TEXT REFERENCES hospitals (id),
    role             TEXT NOT NULL DEFAULT 'pharmacist',
    whatsapp_number  TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
