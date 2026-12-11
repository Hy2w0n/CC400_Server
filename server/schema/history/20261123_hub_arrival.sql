CREATE TABLE public.shipment_hub_arrival (
    shipment_id varchar(50) PRIMARY KEY REFERENCES public.shipment(shipment_id),
    cmd_id uuid NOT NULL REFERENCES public.shipment_hub_command(cmd_id),
    invoice_no varchar(100) NOT NULL,
    hub_id varchar(50) NOT NULL,
    node_id bigint NOT NULL CHECK (node_id BETWEEN 0 AND 4294967295),
    received_at timestamptz NOT NULL,
    retained boolean NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object'),
    source text NOT NULL CHECK (source IN ('STATUS','REGISTRY_REPLAY'))
);
-- Runtime privileges:
GRANT SELECT,INSERT ON public.shipment_hub_arrival TO cc400_aws_ingest;
GRANT SELECT ON public.shipment_hub_arrival TO cc400_aws_dashboard;
GRANT UPDATE (status) ON public.shipment TO cc400_aws_ingest;
