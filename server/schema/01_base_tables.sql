-- PostgreSQL 18.3 • empty database only • public schema • no records or ownership
CREATE TABLE public.device (
    device_id character varying(50) NOT NULL,
    serial_number character varying(100),
    firmware_version character varying(30),
    battery integer,
    status character varying(20),
    registered_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE public.sensor_data (
    data_id bigint NOT NULL,
    device_id character varying(50) NOT NULL,
    shipment_id character varying(50) NOT NULL,
    sequence_no bigint NOT NULL,
    measured_at timestamp without time zone NOT NULL,
    received_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    temperature double precision NOT NULL,
    state character varying(20)
);

CREATE SEQUENCE public.sensor_data_data_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE public.sensor_data_data_id_seq OWNED BY public.sensor_data.data_id;

CREATE TABLE public.shipment (
    shipment_id character varying(50) NOT NULL,
    tracking_number character varying(100),
    product_name character varying(100),
    min_temp double precision,
    max_temp double precision,
    origin character varying(100),
    destination character varying(100),
    started_at timestamp without time zone,
    ended_at timestamp without time zone,
    status character varying(20),
    interval_s integer,
    CONSTRAINT shipment_interval_s_check CHECK (((interval_s >= 1) AND (interval_s <= 65535)))
);

ALTER TABLE ONLY public.sensor_data ALTER COLUMN data_id SET DEFAULT nextval('public.sensor_data_data_id_seq'::regclass);

ALTER TABLE ONLY public.device
    ADD CONSTRAINT device_pkey PRIMARY KEY (device_id);

ALTER TABLE ONLY public.sensor_data
    ADD CONSTRAINT sensor_data_device_id_shipment_id_sequence_no_key UNIQUE (device_id, shipment_id, sequence_no);

ALTER TABLE ONLY public.sensor_data
    ADD CONSTRAINT sensor_data_pkey PRIMARY KEY (data_id);

ALTER TABLE ONLY public.shipment
    ADD CONSTRAINT shipment_pkey PRIMARY KEY (shipment_id);
