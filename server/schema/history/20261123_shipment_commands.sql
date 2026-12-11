CREATE TABLE public.shipment_hub_command (
    cmd_id uuid PRIMARY KEY,
    shipment_id varchar(50) NOT NULL REFERENCES public.shipment(shipment_id),
    invoice_no varchar(100) NOT NULL,
    hub_id varchar(50) NOT NULL,
    node_id bigint NOT NULL CHECK (node_id BETWEEN 0 AND 4294967295),
    device_id varchar(50) NOT NULL REFERENCES public.device(device_id),
    payload jsonb NOT NULL,
    state text NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING','APPLIED','FAILED','CONFLICT')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    attempt_count bigint NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_attempt_at timestamptz,
    last_broker_ack_at timestamptz,
    last_error_type varchar(40),
    lease_token uuid,
    lease_until timestamptz,
    first_result jsonb,
    latest_result jsonb,
    result_received_at timestamptz,
    result_count bigint NOT NULL DEFAULT 0 CHECK (result_count >= 0),
    start_received_at timestamptz,
    attention_reason varchar(50),
    closed_at timestamptz,
    FOREIGN KEY (hub_id,node_id) REFERENCES public.hub_node_status(hub_id,node_id),
    CHECK ((lease_token IS NULL) = (lease_until IS NULL)),
    CHECK (payload = jsonb_build_object('cmd_id',cmd_id::text,'cmd','assign_shipment','invoice_no',invoice_no,'node_id',node_id)),
    CHECK (first_result IS NULL OR jsonb_typeof(first_result)='object'),
    CHECK (latest_result IS NULL OR jsonb_typeof(latest_result)='object')
);
CREATE UNIQUE INDEX shipment_command_active_node ON public.shipment_hub_command(hub_id,node_id)
    WHERE closed_at IS NULL AND state IN ('PENDING','APPLIED','CONFLICT');
CREATE UNIQUE INDEX shipment_command_active_shipment ON public.shipment_hub_command(shipment_id)
    WHERE closed_at IS NULL AND state IN ('PENDING','APPLIED','CONFLICT');
CREATE INDEX shipment_command_pending ON public.shipment_hub_command(next_attempt_at,created_at)
    WHERE closed_at IS NULL AND state='PENDING';
CREATE INDEX shipment_command_history ON public.shipment_hub_command(shipment_id,created_at DESC);

CREATE TABLE public.shipment_start_event (
    event_id uuid PRIMARY KEY,
    cmd_id uuid NOT NULL REFERENCES public.shipment_hub_command(cmd_id),
    hub_id varchar(50) NOT NULL,
    invoice_no varchar(100) NOT NULL,
    node_id bigint NOT NULL CHECK (node_id BETWEEN 0 AND 4294967295),
    start_seq bigint NOT NULL CHECK (start_seq BETWEEN 0 AND 4294967295),
    start_epoch bigint,
    interval_s bigint CHECK (interval_s IS NULL OR interval_s BETWEEN 1 AND 2147483647),
    core_sha256 char(64) NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object'),
    latest_payload jsonb NOT NULL CHECK (jsonb_typeof(latest_payload)='object'),
    first_received_at timestamptz NOT NULL,
    last_received_at timestamptz NOT NULL,
    receipt_count bigint NOT NULL DEFAULT 1 CHECK (receipt_count > 0),
    conflict boolean NOT NULL DEFAULT false,
    UNIQUE (invoice_no,node_id,start_seq)
);

-- Runtime privileges: these grants are also safe to reapply to an existing schema.
GRANT SELECT ON public.shipment_hub_command,public.shipment_start_event TO cc400_aws_dashboard;
GRANT INSERT (cmd_id,shipment_id,invoice_no,hub_id,node_id,device_id,payload)
    ON public.shipment_hub_command TO cc400_aws_dashboard;
GRANT SELECT ON public.shipment_hub_command TO cc400_aws_ingest;
GRANT UPDATE (state,next_attempt_at,attempt_count,last_attempt_at,last_broker_ack_at,last_error_type,
    lease_token,lease_until,first_result,latest_result,result_received_at,result_count,start_received_at,attention_reason,closed_at)
    ON public.shipment_hub_command TO cc400_aws_ingest;
GRANT SELECT,INSERT ON public.shipment_start_event TO cc400_aws_ingest;
GRANT UPDATE (latest_payload,last_received_at,receipt_count,conflict)
    ON public.shipment_start_event TO cc400_aws_ingest;
GRANT UPDATE (status,started_at) ON public.shipment TO cc400_aws_ingest;
