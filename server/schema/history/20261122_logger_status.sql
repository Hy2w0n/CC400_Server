-- Additive registry. Existing rows/tables are not rewritten.
CREATE TABLE public.hub_node_status (
    hub_id varchar(50) NOT NULL,
    node_id bigint NOT NULL CHECK (node_id BETWEEN 0 AND 4294967295),
    device_id varchar(50) NOT NULL UNIQUE REFERENCES public.device(device_id),
    first_received_at timestamptz NOT NULL,
    last_received_at timestamptz NOT NULL,
    last_unretained_at timestamptz,
    latest_payload jsonb NOT NULL CHECK (jsonb_typeof(latest_payload)='object'),
    latest_sha256 char(64) NOT NULL CHECK (latest_sha256 ~ '^[0-9a-f]{64}$'),
    latest_retained boolean NOT NULL,
    receipt_count bigint NOT NULL DEFAULT 1 CHECK (receipt_count>0),
    PRIMARY KEY(hub_id,node_id)
);
CREATE INDEX hub_node_status_received_idx ON public.hub_node_status(last_received_at DESC,hub_id,node_id);
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='coldchain_ingest') THEN
        GRANT SELECT,INSERT,UPDATE ON public.hub_node_status TO coldchain_ingest;
    END IF;
END $$;
