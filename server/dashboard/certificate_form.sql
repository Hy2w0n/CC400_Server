-- Additive only. Historical HTML snapshots remain untouched.
CREATE TABLE IF NOT EXISTS public.shipment_certificate_form (
    certificate_id uuid PRIMARY KEY REFERENCES public.shipment_certificate(certificate_id),
    form_data jsonb NOT NULL,
    template_version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS public.shipment_certificate_receipt (
    receipt_id uuid PRIMARY KEY,
    certificate_id uuid NOT NULL REFERENCES public.shipment_certificate(certificate_id),
    recorded_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL,
    form_data jsonb NOT NULL,
    archived_html text NOT NULL,
    archived_sha256 char(64) NOT NULL CHECK (archived_sha256 ~ '^[0-9a-f]{64}$')
);
CREATE INDEX IF NOT EXISTS shipment_certificate_receipt_history_idx
    ON public.shipment_certificate_receipt(certificate_id, recorded_at DESC, receipt_id);
-- No automatic expiry/deletion. Retention and offsite policy require institutional approval.
