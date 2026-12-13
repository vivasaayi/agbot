-- One-time installation by the database owner, independent of projection refreshes.
BEGIN;
CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public;
CREATE SCHEMA raster;
REVOKE ALL ON SCHEMA raster FROM PUBLIC;
DO $$ BEGIN
 IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='agbot_reader') THEN
   CREATE ROLE agbot_reader NOLOGIN;
 END IF;
END $$;
CREATE ROLE raster_loader NOLOGIN;
CREATE ROLE raster_worker NOLOGIN;
CREATE ROLE raster_edge NOLOGIN;
GRANT USAGE ON SCHEMA raster TO agbot_reader,raster_loader,raster_worker,raster_edge;
CREATE TABLE raster.principals (
 login name PRIMARY KEY,
 org_id text NOT NULL CHECK (org_id<>'' AND org_id<>'unassigned')
);
ALTER TABLE raster.principals ENABLE ROW LEVEL SECURITY;
CREATE POLICY self ON raster.principals FOR SELECT TO raster_loader,raster_worker,raster_edge USING (login=session_user);
GRANT SELECT ON raster.principals TO raster_loader,raster_worker,raster_edge;

CREATE TABLE raster.assets (
 org_id text NOT NULL,
 product_id text NOT NULL CHECK (length(product_id) BETWEEN 1 AND 256),
 field_id text NOT NULL CHECK (length(field_id) BETWEEN 1 AND 256),
 acquired_at timestamptz NOT NULL,
 source_id text CHECK (length(source_id) BETWEEN 1 AND 256),
 gsd_m_per_px double precision CHECK (gsd_m_per_px>0 AND gsd_m_per_px<'Infinity'::double precision),
 bucket text NOT NULL,
 object_key text NOT NULL,
 version text NOT NULL CHECK (version NOT IN ('','null')),
 digest text NOT NULL CHECK (digest ~ '^[a-f0-9]{64}$'),
 bytes bigint NOT NULL CHECK (bytes BETWEEN 1 AND 4294967296),
 created_at timestamptz NOT NULL DEFAULT now(),
 state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','ready','dead')),
 attempts int NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
 token uuid,
 expires timestamptz,
 available timestamptz NOT NULL DEFAULT now(),
 failure text,
 footprint geometry(Polygon,4326),
 mean double precision CHECK (mean BETWEEN -1 AND 1),
 valid_fraction double precision CHECK (valid_fraction>0 AND valid_fraction<=1),
 PRIMARY KEY(org_id,product_id),
 CHECK ((state='running')=(token IS NOT NULL AND expires IS NOT NULL)),
 CHECK (state<>'ready' OR (mean IS NOT NULL AND valid_fraction IS NOT NULL AND footprint IS NOT NULL
    AND ST_IsValid(footprint) AND ST_Area(footprint)>0))
);
CREATE INDEX raster_geometry ON raster.assets USING gist(footprint) WHERE state='ready';
CREATE INDEX raster_pending ON raster.assets(org_id,created_at) WHERE state IN ('queued','running');
CREATE INDEX raster_history ON raster.assets(org_id,field_id,acquired_at) WHERE state='ready';
ALTER TABLE raster.assets ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_jobs ON raster.assets TO raster_loader,raster_worker
 USING (org_id=(SELECT org_id FROM raster.principals WHERE login=session_user));
CREATE POLICY freeze_terminal ON raster.assets AS RESTRICTIVE FOR UPDATE TO raster_worker
 USING (state IN ('queued','running')) WITH CHECK (true);
CREATE POLICY edge ON raster.assets FOR SELECT TO raster_edge
 USING (state='ready' AND org_id=(SELECT org_id FROM raster.principals WHERE login=session_user));
CREATE POLICY published ON raster.assets FOR SELECT TO agbot_reader
 USING (state='ready' AND org_id=current_setting('agbot.org',true));
GRANT SELECT(org_id,field_id,product_id,acquired_at,footprint,mean,valid_fraction,state) ON raster.assets TO agbot_reader;
GRANT SELECT ON raster.assets TO raster_loader,raster_worker,raster_edge;
GRANT INSERT(org_id,field_id,product_id,acquired_at,source_id,gsd_m_per_px,bucket,object_key,version,digest,bytes)
 ON raster.assets TO raster_loader;
GRANT UPDATE(state,attempts,token,expires,available,failure,footprint,mean,valid_fraction)
 ON raster.assets TO raster_worker;
COMMIT;
