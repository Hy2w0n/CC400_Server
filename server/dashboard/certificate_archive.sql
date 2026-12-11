-- Additive migration: no existing table or row is changed.
CREATE TABLE public.shipment_certificate (
    certificate_id uuid PRIMARY KEY,
    document_number text NOT NULL UNIQUE,
    shipment_id varchar(100) NOT NULL,
    captured_at timestamptz NOT NULL,
    preview_html text NOT NULL,
    preview_sha256 char(64) NOT NULL,
    issued_at timestamptz,
    archived_html text,
    archived_sha256 char(64),
    template_version text NOT NULL DEFAULT 'archive-v1',
    CHECK (preview_sha256 ~ '^[0-9a-f]{64}$'),
    CHECK ((issued_at IS NULL AND archived_html IS NULL AND archived_sha256 IS NULL)
        OR (issued_at IS NOT NULL AND archived_html IS NOT NULL
            AND archived_sha256 IS NOT NULL AND archived_sha256 ~ '^[0-9a-f]{64}$'))
);
CREATE INDEX shipment_certificate_history_idx
    ON public.shipment_certificate (shipment_id, issued_at DESC, certificate_id)
    WHERE issued_at IS NOT NULL;
-- No foreign key: preserve issued documents if the operating shipment is later removed.
