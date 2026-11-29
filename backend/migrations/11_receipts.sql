CREATE TABLE IF NOT EXISTS cutting_receipts (
    receipt_no VARCHAR(24) PRIMARY KEY,
    proof_code VARCHAR(20) NOT NULL REFERENCES proofs(code),
    revision INTEGER NOT NULL CHECK (revision > 0),
    glyph VARCHAR(1) NOT NULL,
    face_code VARCHAR(20) NOT NULL REFERENCES typefaces(code),
    receipt_version INTEGER NOT NULL CHECK (receipt_version > 0),
    result VARCHAR(10) NOT NULL CHECK (result IN ('qualified', 'rework', 'withdrawn')),
    received_by VARCHAR(120) NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (proof_code, glyph, receipt_version)
);
