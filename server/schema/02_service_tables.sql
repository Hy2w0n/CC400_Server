-- PostgreSQL 18.3 • empty database only • public schema • no records or ownership
CREATE TABLE public.hub_node_status (
    hub_id character varying(50) NOT NULL,
    node_id bigint NOT NULL,
    device_id character varying(50) NOT NULL,
    first_received_at timestamp with time zone NOT NULL,
    last_received_at timestamp with time zone NOT NULL,
    last_unretained_at timestamp with time zone,
    latest_payload jsonb NOT NULL,
    latest_sha256 character(64) NOT NULL,
    latest_retained boolean NOT NULL,
    receipt_count bigint DEFAULT 1 NOT NULL,
    CONSTRAINT hub_node_status_latest_payload_check CHECK ((jsonb_typeof(latest_payload) = 'object'::text)),
    CONSTRAINT hub_node_status_latest_sha256_check CHECK ((latest_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT hub_node_status_node_id_check CHECK (((node_id >= 0) AND (node_id <= '4294967295'::bigint))),
    CONSTRAINT hub_node_status_receipt_count_check CHECK ((receipt_count > 0))
);

CREATE TABLE public.ingest_batch (
    ingest_batch_id uuid NOT NULL,
    hub_id character varying(50) NOT NULL,
    batch_id character varying(100) NOT NULL,
    node_id bigint NOT NULL,
    core_sha256 character(64) NOT NULL,
    payload jsonb NOT NULL,
    latest_payload jsonb NOT NULL,
    invoice_no character varying(100),
    shipment_id character varying(50),
    match_status character varying(32) NOT NULL,
    time_synced boolean NOT NULL,
    t0_epoch bigint,
    interval_s integer,
    seq_from bigint NOT NULL,
    seq_to bigint NOT NULL,
    record_count integer NOT NULL,
    first_received_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    last_received_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    stored_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    receipt_count bigint DEFAULT 1 NOT NULL,
    CONSTRAINT ingest_batch_check CHECK (((seq_to >= seq_from) AND (record_count = ((seq_to - seq_from) + 1)))),
    CONSTRAINT ingest_batch_check1 CHECK (((NOT time_synced) OR ((t0_epoch IS NOT NULL) AND (interval_s IS NOT NULL) AND (interval_s > 0)))),
    CONSTRAINT ingest_batch_core_sha256_check CHECK ((core_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ingest_batch_match_status_check CHECK (((match_status)::text = ANY (ARRAY['MATCHED'::text, 'MISSING_INVOICE'::text, 'UNKNOWN_INVOICE'::text, 'AMBIGUOUS_INVOICE'::text, 'INVOICE_CONFLICT'::text]))),
    CONSTRAINT ingest_batch_node_id_check CHECK (((node_id >= 0) AND (node_id <= '4294967295'::bigint))),
    CONSTRAINT ingest_batch_receipt_count_check CHECK ((receipt_count > 0)),
    CONSTRAINT ingest_batch_record_count_check CHECK (((record_count >= 1) AND (record_count <= 73))),
    CONSTRAINT ingest_batch_seq_from_check CHECK (((seq_from >= 0) AND (seq_from <= '4294967295'::bigint))),
    CONSTRAINT ingest_batch_seq_to_check CHECK (((seq_to >= 0) AND (seq_to <= '4294967295'::bigint)))
);

CREATE TABLE public.ingest_record (
    ingest_record_id bigint NOT NULL,
    ingest_batch_id uuid NOT NULL,
    device_id character varying(50) NOT NULL,
    sequence_no bigint NOT NULL,
    raw_temperature smallint NOT NULL,
    temperature double precision NOT NULL,
    flags smallint NOT NULL,
    battery_raw smallint,
    time_synced boolean NOT NULL,
    measured_at timestamp without time zone,
    received_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    sensor_data_id bigint,
    projection_status character varying(32) NOT NULL,
    CONSTRAINT ingest_record_battery_raw_check CHECK (((battery_raw >= 0) AND (battery_raw <= 254))),
    CONSTRAINT ingest_record_check CHECK (((time_synced AND (measured_at IS NOT NULL)) OR ((NOT time_synced) AND (measured_at IS NULL)))),
    CONSTRAINT ingest_record_check1 CHECK ((((projection_status)::text = 'PROJECTED'::text) = (sensor_data_id IS NOT NULL))),
    CONSTRAINT ingest_record_flags_check CHECK (((flags >= 0) AND (flags <= 255))),
    CONSTRAINT ingest_record_projection_status_check CHECK (((projection_status)::text = ANY (ARRAY['PROJECTED'::text, 'UNMATCHED_INVOICE'::text, 'NO_MEASUREMENT_TIME'::text, 'PROJECTION_CONFLICT'::text]))),
    CONSTRAINT ingest_record_sequence_no_check CHECK (((sequence_no >= 0) AND (sequence_no <= '4294967295'::bigint)))
);

CREATE SEQUENCE public.ingest_record_ingest_record_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.ingest_record_ingest_record_id_seq OWNED BY public.ingest_record.ingest_record_id;

CREATE TABLE public.shipment_arrival (
    shipment_id character varying(50) NOT NULL,
    request_id uuid NOT NULL,
    arrived_at timestamp with time zone NOT NULL,
    confirmed_by text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    recorded_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT shipment_arrival_confirmed_by_check CHECK (((length(btrim(confirmed_by)) >= 1) AND (length(btrim(confirmed_by)) <= 100))),
    CONSTRAINT shipment_arrival_note_check CHECK ((length(note) <= 500))
);

CREATE TABLE public.shipment_certificate (
    certificate_id uuid NOT NULL,
    document_number text NOT NULL,
    shipment_id character varying(100) NOT NULL,
    captured_at timestamp with time zone NOT NULL,
    preview_html text NOT NULL,
    preview_sha256 character(64) NOT NULL,
    issued_at timestamp with time zone,
    archived_html text,
    archived_sha256 character(64),
    template_version text DEFAULT 'archive-v1'::text NOT NULL,
    CONSTRAINT shipment_certificate_check CHECK ((((issued_at IS NULL) AND (archived_html IS NULL) AND (archived_sha256 IS NULL)) OR ((issued_at IS NOT NULL) AND (archived_html IS NOT NULL) AND (archived_sha256 IS NOT NULL) AND (archived_sha256 ~ '^[0-9a-f]{64}$'::text)))),
    CONSTRAINT shipment_certificate_preview_sha256_check CHECK ((preview_sha256 ~ '^[0-9a-f]{64}$'::text))
);

CREATE TABLE public.shipment_certificate_form (
    certificate_id uuid NOT NULL,
    form_data jsonb NOT NULL,
    template_version text NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);

CREATE TABLE public.shipment_certificate_receipt (
    receipt_id uuid NOT NULL,
    certificate_id uuid NOT NULL,
    recorded_at timestamp with time zone NOT NULL,
    received_at timestamp with time zone NOT NULL,
    form_data jsonb NOT NULL,
    archived_html text NOT NULL,
    archived_sha256 character(64) NOT NULL,
    CONSTRAINT shipment_certificate_receipt_archived_sha256_check CHECK ((archived_sha256 ~ '^[0-9a-f]{64}$'::text))
);

CREATE TABLE public.shipment_hub_arrival (
    shipment_id character varying(50) NOT NULL,
    cmd_id uuid NOT NULL,
    invoice_no character varying(100) NOT NULL,
    hub_id character varying(50) NOT NULL,
    node_id bigint NOT NULL,
    received_at timestamp with time zone NOT NULL,
    retained boolean NOT NULL,
    payload jsonb NOT NULL,
    source text NOT NULL,
    CONSTRAINT shipment_hub_arrival_node_id_check CHECK (((node_id >= 0) AND (node_id <= '4294967295'::bigint))),
    CONSTRAINT shipment_hub_arrival_payload_check CHECK ((jsonb_typeof(payload) = 'object'::text)),
    CONSTRAINT shipment_hub_arrival_source_check CHECK ((source = ANY (ARRAY['STATUS'::text, 'REGISTRY_REPLAY'::text])))
);

CREATE TABLE public.shipment_hub_command (
    cmd_id uuid NOT NULL,
    shipment_id character varying(50) NOT NULL,
    invoice_no character varying(100) NOT NULL,
    hub_id character varying(50) NOT NULL,
    node_id bigint NOT NULL,
    device_id character varying(50) NOT NULL,
    payload jsonb NOT NULL,
    state text DEFAULT 'PENDING'::text NOT NULL,
    created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    next_attempt_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    attempt_count bigint DEFAULT 0 NOT NULL,
    last_attempt_at timestamp with time zone,
    last_broker_ack_at timestamp with time zone,
    last_error_type character varying(40),
    lease_token uuid,
    lease_until timestamp with time zone,
    first_result jsonb,
    latest_result jsonb,
    result_received_at timestamp with time zone,
    result_count bigint DEFAULT 0 NOT NULL,
    start_received_at timestamp with time zone,
    attention_reason character varying(50),
    closed_at timestamp with time zone,
    CONSTRAINT shipment_command_config_payload CHECK (((((payload - 'config'::text) = jsonb_build_object('cmd_id', (cmd_id)::text, 'cmd', 'assign_shipment', 'invoice_no', invoice_no, 'node_id', node_id)) AND ((NOT (payload ? 'config'::text)) OR ((jsonb_typeof((payload -> 'config'::text)) = 'object'::text) AND ((payload -> 'config'::text) = jsonb_build_object('interval_s', ((payload -> 'config'::text) -> 'interval_s'::text), 'temp_high_c', ((payload -> 'config'::text) -> 'temp_high_c'::text), 'temp_low_c', ((payload -> 'config'::text) -> 'temp_low_c'::text))) AND (jsonb_typeof(((payload -> 'config'::text) -> 'interval_s'::text)) = 'number'::text) AND (((((payload -> 'config'::text) ->> 'interval_s'::text))::numeric >= (1)::numeric) AND ((((payload -> 'config'::text) ->> 'interval_s'::text))::numeric <= (65535)::numeric)) AND (trunc((((payload -> 'config'::text) ->> 'interval_s'::text))::numeric) = (((payload -> 'config'::text) ->> 'interval_s'::text))::numeric) AND (jsonb_typeof(((payload -> 'config'::text) -> 'temp_high_c'::text)) = 'number'::text) AND (jsonb_typeof(((payload -> 'config'::text) -> 'temp_low_c'::text)) = 'number'::text) AND (((((payload -> 'config'::text) ->> 'temp_high_c'::text))::numeric >= ('-55'::integer)::numeric) AND ((((payload -> 'config'::text) ->> 'temp_high_c'::text))::numeric <= (125)::numeric)) AND (((((payload -> 'config'::text) ->> 'temp_low_c'::text))::numeric >= ('-55'::integer)::numeric) AND ((((payload -> 'config'::text) ->> 'temp_low_c'::text))::numeric <= (125)::numeric)) AND ((((payload -> 'config'::text) ->> 'temp_low_c'::text))::numeric < (((payload -> 'config'::text) ->> 'temp_high_c'::text))::numeric) AND (round((((payload -> 'config'::text) ->> 'temp_low_c'::text))::numeric, 2) = (((payload -> 'config'::text) ->> 'temp_low_c'::text))::numeric) AND (round((((payload -> 'config'::text) ->> 'temp_high_c'::text))::numeric, 2) = (((payload -> 'config'::text) ->> 'temp_high_c'::text))::numeric)))) IS TRUE)),
    CONSTRAINT shipment_hub_command_attempt_count_check CHECK ((attempt_count >= 0)),
    CONSTRAINT shipment_hub_command_check CHECK (((lease_token IS NULL) = (lease_until IS NULL))),
    CONSTRAINT shipment_hub_command_first_result_check CHECK (((first_result IS NULL) OR (jsonb_typeof(first_result) = 'object'::text))),
    CONSTRAINT shipment_hub_command_latest_result_check CHECK (((latest_result IS NULL) OR (jsonb_typeof(latest_result) = 'object'::text))),
    CONSTRAINT shipment_hub_command_node_id_check CHECK (((node_id >= 0) AND (node_id <= '4294967295'::bigint))),
    CONSTRAINT shipment_hub_command_result_count_check CHECK ((result_count >= 0)),
    CONSTRAINT shipment_hub_command_state_check CHECK ((state = ANY (ARRAY['PENDING'::text, 'APPLIED'::text, 'FAILED'::text, 'CONFLICT'::text])))
);

CREATE TABLE public.shipment_start_event (
    event_id uuid NOT NULL,
    cmd_id uuid NOT NULL,
    hub_id character varying(50) NOT NULL,
    invoice_no character varying(100) NOT NULL,
    node_id bigint NOT NULL,
    start_seq bigint NOT NULL,
    start_epoch bigint,
    interval_s bigint,
    core_sha256 character(64) NOT NULL,
    payload jsonb NOT NULL,
    latest_payload jsonb NOT NULL,
    first_received_at timestamp with time zone NOT NULL,
    last_received_at timestamp with time zone NOT NULL,
    receipt_count bigint DEFAULT 1 NOT NULL,
    conflict boolean DEFAULT false NOT NULL,
    CONSTRAINT shipment_start_event_interval_s_check CHECK (((interval_s IS NULL) OR ((interval_s >= 1) AND (interval_s <= 2147483647)))),
    CONSTRAINT shipment_start_event_latest_payload_check CHECK ((jsonb_typeof(latest_payload) = 'object'::text)),
    CONSTRAINT shipment_start_event_node_id_check CHECK (((node_id >= 0) AND (node_id <= '4294967295'::bigint))),
    CONSTRAINT shipment_start_event_payload_check CHECK ((jsonb_typeof(payload) = 'object'::text)),
    CONSTRAINT shipment_start_event_receipt_count_check CHECK ((receipt_count > 0)),
    CONSTRAINT shipment_start_event_start_seq_check CHECK (((start_seq >= 0) AND (start_seq <= '4294967295'::bigint)))
);

ALTER TABLE ONLY public.ingest_record ALTER COLUMN ingest_record_id SET DEFAULT nextval('public.ingest_record_ingest_record_id_seq'::regclass);

ALTER TABLE ONLY public.hub_node_status
    ADD CONSTRAINT hub_node_status_device_id_key UNIQUE (device_id);

ALTER TABLE ONLY public.hub_node_status
    ADD CONSTRAINT hub_node_status_pkey PRIMARY KEY (hub_id, node_id);

ALTER TABLE ONLY public.ingest_batch
    ADD CONSTRAINT ingest_batch_hub_id_batch_id_key UNIQUE (hub_id, batch_id);

ALTER TABLE ONLY public.ingest_batch
    ADD CONSTRAINT ingest_batch_pkey PRIMARY KEY (ingest_batch_id);

ALTER TABLE ONLY public.ingest_record
    ADD CONSTRAINT ingest_record_ingest_batch_id_sequence_no_key UNIQUE (ingest_batch_id, sequence_no);

ALTER TABLE ONLY public.ingest_record
    ADD CONSTRAINT ingest_record_pkey PRIMARY KEY (ingest_record_id);

ALTER TABLE ONLY public.shipment_arrival
    ADD CONSTRAINT shipment_arrival_pkey PRIMARY KEY (shipment_id);

ALTER TABLE ONLY public.shipment_arrival
    ADD CONSTRAINT shipment_arrival_request_id_key UNIQUE (request_id);

ALTER TABLE ONLY public.shipment_certificate
    ADD CONSTRAINT shipment_certificate_document_number_key UNIQUE (document_number);

ALTER TABLE ONLY public.shipment_certificate_form
    ADD CONSTRAINT shipment_certificate_form_pkey PRIMARY KEY (certificate_id);

ALTER TABLE ONLY public.shipment_certificate
    ADD CONSTRAINT shipment_certificate_pkey PRIMARY KEY (certificate_id);

ALTER TABLE ONLY public.shipment_certificate_receipt
    ADD CONSTRAINT shipment_certificate_receipt_pkey PRIMARY KEY (receipt_id);

ALTER TABLE ONLY public.shipment_hub_arrival
    ADD CONSTRAINT shipment_hub_arrival_pkey PRIMARY KEY (shipment_id);

ALTER TABLE ONLY public.shipment_hub_command
    ADD CONSTRAINT shipment_hub_command_pkey PRIMARY KEY (cmd_id);

ALTER TABLE ONLY public.shipment_start_event
    ADD CONSTRAINT shipment_start_event_invoice_no_node_id_start_seq_key UNIQUE (invoice_no, node_id, start_seq);

ALTER TABLE ONLY public.shipment_start_event
    ADD CONSTRAINT shipment_start_event_pkey PRIMARY KEY (event_id);

CREATE INDEX hub_node_status_received_idx ON public.hub_node_status USING btree (last_received_at DESC, hub_id, node_id);

CREATE INDEX ingest_batch_received_idx ON public.ingest_batch USING btree (first_received_at DESC);

CREATE INDEX ingest_batch_shipment_idx ON public.ingest_batch USING btree (shipment_id);

CREATE INDEX ingest_record_received_idx ON public.ingest_record USING btree (received_at DESC, ingest_record_id DESC);

CREATE INDEX ingest_record_sensor_idx ON public.ingest_record USING btree (sensor_data_id) WHERE (sensor_data_id IS NOT NULL);

CREATE INDEX shipment_certificate_history_idx ON public.shipment_certificate USING btree (shipment_id, issued_at DESC, certificate_id) WHERE (issued_at IS NOT NULL);

CREATE INDEX shipment_certificate_receipt_history_idx ON public.shipment_certificate_receipt USING btree (certificate_id, recorded_at DESC, receipt_id);

CREATE UNIQUE INDEX shipment_command_active_node ON public.shipment_hub_command USING btree (hub_id, node_id) WHERE ((closed_at IS NULL) AND (state = ANY (ARRAY['PENDING'::text, 'APPLIED'::text, 'CONFLICT'::text])));

CREATE UNIQUE INDEX shipment_command_active_shipment ON public.shipment_hub_command USING btree (shipment_id) WHERE ((closed_at IS NULL) AND (state = ANY (ARRAY['PENDING'::text, 'APPLIED'::text, 'CONFLICT'::text])));

CREATE INDEX shipment_command_history ON public.shipment_hub_command USING btree (shipment_id, created_at DESC);

CREATE INDEX shipment_command_pending ON public.shipment_hub_command USING btree (next_attempt_at, created_at) WHERE ((closed_at IS NULL) AND (state = 'PENDING'::text));

ALTER TABLE ONLY public.hub_node_status
    ADD CONSTRAINT hub_node_status_device_id_fkey FOREIGN KEY (device_id) REFERENCES public.device(device_id);

ALTER TABLE ONLY public.ingest_batch
    ADD CONSTRAINT ingest_batch_shipment_id_fkey FOREIGN KEY (shipment_id) REFERENCES public.shipment(shipment_id);

ALTER TABLE ONLY public.ingest_record
    ADD CONSTRAINT ingest_record_device_id_fkey FOREIGN KEY (device_id) REFERENCES public.device(device_id);

ALTER TABLE ONLY public.ingest_record
    ADD CONSTRAINT ingest_record_ingest_batch_id_fkey FOREIGN KEY (ingest_batch_id) REFERENCES public.ingest_batch(ingest_batch_id);

ALTER TABLE ONLY public.ingest_record
    ADD CONSTRAINT ingest_record_sensor_data_id_fkey FOREIGN KEY (sensor_data_id) REFERENCES public.sensor_data(data_id);

ALTER TABLE ONLY public.shipment_arrival
    ADD CONSTRAINT shipment_arrival_shipment_id_fkey FOREIGN KEY (shipment_id) REFERENCES public.shipment(shipment_id);

ALTER TABLE ONLY public.shipment_certificate_form
    ADD CONSTRAINT shipment_certificate_form_certificate_id_fkey FOREIGN KEY (certificate_id) REFERENCES public.shipment_certificate(certificate_id);

ALTER TABLE ONLY public.shipment_certificate_receipt
    ADD CONSTRAINT shipment_certificate_receipt_certificate_id_fkey FOREIGN KEY (certificate_id) REFERENCES public.shipment_certificate(certificate_id);

ALTER TABLE ONLY public.shipment_hub_arrival
    ADD CONSTRAINT shipment_hub_arrival_cmd_id_fkey FOREIGN KEY (cmd_id) REFERENCES public.shipment_hub_command(cmd_id);

ALTER TABLE ONLY public.shipment_hub_arrival
    ADD CONSTRAINT shipment_hub_arrival_shipment_id_fkey FOREIGN KEY (shipment_id) REFERENCES public.shipment(shipment_id);

ALTER TABLE ONLY public.shipment_hub_command
    ADD CONSTRAINT shipment_hub_command_device_id_fkey FOREIGN KEY (device_id) REFERENCES public.device(device_id);

ALTER TABLE ONLY public.shipment_hub_command
    ADD CONSTRAINT shipment_hub_command_hub_id_node_id_fkey FOREIGN KEY (hub_id, node_id) REFERENCES public.hub_node_status(hub_id, node_id);

ALTER TABLE ONLY public.shipment_hub_command
    ADD CONSTRAINT shipment_hub_command_shipment_id_fkey FOREIGN KEY (shipment_id) REFERENCES public.shipment(shipment_id);

ALTER TABLE ONLY public.shipment_start_event
    ADD CONSTRAINT shipment_start_event_cmd_id_fkey FOREIGN KEY (cmd_id) REFERENCES public.shipment_hub_command(cmd_id);
