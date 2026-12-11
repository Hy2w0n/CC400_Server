CREATE TABLE public.ingest_batch (
    ingest_batch_id uuid PRIMARY KEY,
    hub_id varchar(50) NOT NULL,
    batch_id varchar(100) NOT NULL,
    node_id bigint NOT NULL CHECK (node_id BETWEEN 0 AND 4294967295),
    core_sha256 char(64) NOT NULL CHECK (core_sha256 ~ '^[0-9a-f]{64}$'),
    payload jsonb NOT NULL,
    latest_payload jsonb NOT NULL,
    invoice_no varchar(100),
    shipment_id varchar(50) REFERENCES public.shipment(shipment_id),
    match_status varchar(32) NOT NULL CHECK (match_status::text IN
        ('MATCHED'::text,'MISSING_INVOICE'::text,'UNKNOWN_INVOICE'::text,'AMBIGUOUS_INVOICE'::text,'INVOICE_CONFLICT'::text)),
    time_synced boolean NOT NULL,
    t0_epoch bigint,
    interval_s integer,
    seq_from bigint NOT NULL CHECK (seq_from BETWEEN 0 AND 4294967295),
    seq_to bigint NOT NULL CHECK (seq_to BETWEEN 0 AND 4294967295),
    record_count integer NOT NULL CHECK (record_count BETWEEN 1 AND 73),
    first_received_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_received_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    stored_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    receipt_count bigint NOT NULL DEFAULT 1 CHECK (receipt_count > 0),
    UNIQUE(hub_id,batch_id),
    CHECK (seq_to >= seq_from AND record_count=seq_to-seq_from+1),
    CHECK (NOT time_synced OR (t0_epoch IS NOT NULL AND interval_s IS NOT NULL AND interval_s > 0))
);

CREATE TABLE public.ingest_record (
    ingest_record_id bigserial PRIMARY KEY,
    ingest_batch_id uuid NOT NULL REFERENCES public.ingest_batch(ingest_batch_id),
    device_id varchar(50) NOT NULL REFERENCES public.device(device_id),
    sequence_no bigint NOT NULL CHECK (sequence_no BETWEEN 0 AND 4294967295),
    raw_temperature smallint NOT NULL,
    temperature double precision NOT NULL,
    flags smallint NOT NULL CHECK (flags BETWEEN 0 AND 255),
    battery_raw smallint CHECK (battery_raw BETWEEN 0 AND 254),
    time_synced boolean NOT NULL,
    measured_at timestamp without time zone,
    received_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    sensor_data_id bigint REFERENCES public.sensor_data(data_id),
    projection_status varchar(32) NOT NULL CHECK (projection_status::text IN
        ('PROJECTED'::text,'UNMATCHED_INVOICE'::text,'NO_MEASUREMENT_TIME'::text,'PROJECTION_CONFLICT'::text)),
    UNIQUE(ingest_batch_id,sequence_no),
    CHECK ((time_synced AND measured_at IS NOT NULL) OR (NOT time_synced AND measured_at IS NULL)),
    CHECK ((projection_status='PROJECTED') = (sensor_data_id IS NOT NULL))
);
CREATE INDEX ingest_batch_shipment_idx ON public.ingest_batch(shipment_id);
CREATE INDEX ingest_batch_received_idx ON public.ingest_batch(first_received_at DESC);
CREATE INDEX ingest_record_received_idx ON public.ingest_record(received_at DESC,ingest_record_id DESC);
CREATE INDEX ingest_record_sensor_idx ON public.ingest_record(sensor_data_id) WHERE sensor_data_id IS NOT NULL;
