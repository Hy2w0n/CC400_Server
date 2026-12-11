CREATE TABLE public.shipment_arrival (
    shipment_id varchar(50) PRIMARY KEY REFERENCES public.shipment(shipment_id),
    request_id uuid NOT NULL UNIQUE,
    arrived_at timestamptz NOT NULL,
    confirmed_by text NOT NULL CHECK (length(btrim(confirmed_by)) BETWEEN 1 AND 100),
    note text NOT NULL DEFAULT '' CHECK (length(note)<=500),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
-- Runtime privileges:
GRANT SELECT,INSERT ON public.shipment_arrival TO cc400_aws_dashboard;
GRANT UPDATE (status,ended_at) ON public.shipment TO cc400_aws_dashboard;
