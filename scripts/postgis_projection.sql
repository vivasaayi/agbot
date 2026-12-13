-- Full snapshot replacement for a dedicated database. Run through
-- postgis_projection.py, which appends COMMIT only when explicitly applying.
BEGIN;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '10min';
SET LOCAL search_path = pg_catalog, public;
SELECT pg_advisory_xact_lock(hashtextextended('agbot.spatial.projection.v1',0));
-- Reserve the schema for this projection. Never adopt or overwrite
-- similarly named tables from an unrelated schema.
SELECT to_regnamespace('agbot') IS NULL AS initialize \gset
\if :initialize
CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public;
CREATE SCHEMA agbot;
REVOKE ALL ON SCHEMA agbot FROM PUBLIC;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='agbot_reader') THEN
        CREATE ROLE agbot_reader NOLOGIN;
    END IF;
END $$;

CREATE TABLE agbot.refresh_state (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    generation bigint NOT NULL,
    refreshed_at timestamptz NOT NULL,
    field_count bigint NOT NULL,
    product_count bigint NOT NULL
);
CREATE TABLE agbot.fields (
    field_id text PRIMARY KEY,
    org_id text NOT NULL CHECK (org_id <> ''),
    boundary geometry(Geometry,4326) NOT NULL CHECK (
        GeometryType(boundary) IN ('POLYGON','MULTIPOLYGON')
        AND ST_IsValid(boundary) AND NOT ST_IsEmpty(boundary)
    ),
    UNIQUE (org_id,field_id)
);
CREATE TABLE agbot.products (
    product_id text PRIMARY KEY,
    org_id text NOT NULL CHECK (org_id <> ''),
    field_id text,
    kind text NOT NULL,
    footprint geometry(Geometry,4326) CHECK (ST_IsValid(footprint) AND NOT ST_IsEmpty(footprint)),
    FOREIGN KEY (org_id,field_id) REFERENCES agbot.fields(org_id,field_id)
);
CREATE INDEX agbot_field_geometry ON agbot.fields USING gist(boundary);
CREATE INDEX agbot_product_geometry ON agbot.products USING gist(footprint);
CREATE INDEX agbot_product_org ON agbot.products(org_id,field_id,kind);
GRANT USAGE ON SCHEMA agbot TO agbot_reader;
GRANT SELECT ON agbot.fields,agbot.products TO agbot_reader;
ALTER TABLE agbot.fields ENABLE ROW LEVEL SECURITY;
ALTER TABLE agbot.products ENABLE ROW LEVEL SECURITY;
CREATE POLICY by_owner ON agbot.fields FOR SELECT TO agbot_reader
    USING (org_id = current_setting('agbot.org',true));
CREATE POLICY by_owner ON agbot.products FOR SELECT TO agbot_reader
    USING (org_id = current_setting('agbot.org',true));

\endif
-- Upgrade an existing projection within the same transaction as its data.
SELECT to_regclass('agbot.spatial_revisions') IS NULL AS add_revisions \gset
\if :add_revisions
CREATE TABLE agbot.spatial_revisions (
    org_id text NOT NULL CHECK (org_id <> ''),
    layer text NOT NULL CHECK (layer IN ('fields','products')),
    revision text NOT NULL CHECK (revision ~ '^[0-9A-F]{32}$'),
    PRIMARY KEY (org_id,layer)
);
ALTER TABLE agbot.spatial_revisions ENABLE ROW LEVEL SECURITY;
CREATE POLICY by_owner ON agbot.spatial_revisions FOR SELECT TO agbot_reader
    USING (org_id = current_setting('agbot.org',true));
GRANT SELECT ON agbot.spatial_revisions TO agbot_reader;
\endif
ALTER TABLE agbot.refresh_state ADD COLUMN IF NOT EXISTS source_id text;
ALTER TABLE agbot.refresh_state ADD COLUMN IF NOT EXISTS change_id text;
-- On a subsequent run, fail before replacing data if the role or schema
-- no longer satisfies the read-only contract. Do not re-lock for DDL.
DO $$
BEGIN
    PERFORM generation FROM agbot.refresh_state LIMIT 0;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='agbot_reader'
                AND (rolcanlogin OR rolsuper OR rolbypassrls OR rolcreaterole))
       OR has_table_privilege('agbot_reader','agbot.spatial_revisions','INSERT,UPDATE,DELETE,TRUNCATE')
       OR has_table_privilege('agbot_reader','agbot.fields','INSERT,UPDATE,DELETE,TRUNCATE')
       OR has_table_privilege('agbot_reader','agbot.products','INSERT,UPDATE,DELETE,TRUNCATE')
    THEN RAISE EXCEPTION 'unsafe agbot_reader role'; END IF;
END $$;
CREATE TEMP TABLE raw (payload text) ON COMMIT DROP;
COPY raw FROM STDIN;
-- INPUT_ROWS
\.
CREATE TEMP TABLE decoded ON COMMIT DROP AS
    SELECT convert_from(decode(payload,'base64'),'UTF8')::jsonb doc FROM raw;
-- Pin a dedicated PostGIS database to the original SQLite lineage.
-- A scheduled job must also fail if a newer import won the advisory lock.
DO $$
DECLARE
    incoming jsonb;
BEGIN
    SELECT doc INTO STRICT incoming FROM decoded WHERE doc->>'entity'='source';
    IF EXISTS (SELECT FROM agbot.refresh_state
               WHERE source_id IS NOT NULL AND source_id <> incoming->>'source')
       OR (incoming->>'generation' IS NOT NULL AND NOT EXISTS (
           SELECT FROM agbot.refresh_state WHERE generation=(incoming->>'generation')::bigint
       )) THEN RAISE EXCEPTION 'projection changed or mismatched source'; END IF;
END $$;
DELETE FROM agbot.spatial_revisions;
INSERT INTO agbot.spatial_revisions(org_id,layer,revision)
    SELECT doc->>'org',doc->>'layer',doc->>'revision' FROM decoded WHERE doc->>'entity'='revision';
CREATE TEMP TABLE expected ON COMMIT DROP AS
SELECT doc->>'id' AS id, doc->>'org' AS org, doc->>'entity' AS entity,
       doc->>'field' AS field_id, doc->>'kind' AS kind,
       CASE WHEN doc->>'entity'='field' THEN ST_GeomFromGeoJSON(doc->'boundary')
            WHEN jsonb_typeof(doc->'bounds')='array' THEN ST_Envelope(ST_MakeEnvelope(
                (doc->'bounds'->>0)::float8,(doc->'bounds'->>1)::float8,
                (doc->'bounds'->>2)::float8,(doc->'bounds'->>3)::float8,4326))
       END AS geom
FROM decoded WHERE doc->>'entity' IN ('field','product');
CREATE INDEX ON expected(org,entity,id);
ANALYZE expected;

-- Reconcile changed IDs and removals atomically. Avoid TRUNCATE, which
-- does not preserve old snapshots for readers already in a transaction.
DELETE FROM agbot.products;
DELETE FROM agbot.fields;
INSERT INTO agbot.fields(field_id,org_id,boundary)
    SELECT id, org, geom FROM expected WHERE entity='field';
INSERT INTO agbot.products(product_id,org_id,field_id,kind,footprint)
    SELECT id, org, field_id, kind, geom FROM expected WHERE entity='product';
ANALYZE agbot.fields;
ANALYZE agbot.products;

-- Verify the import before committing. Reader checks use the application
-- role, never an owner or BYPASSRLS role.
DO $$
DECLARE
    tenant text;
    wanted text[];
    actual text[];
    world geometry := ST_MakeEnvelope(-180,-90,180,90,4326);
BEGIN
    IF ROW((SELECT count(*) FROM agbot.fields), (SELECT count(*) FROM agbot.products),
           (SELECT count(DISTINCT org) FROM expected)) IS DISTINCT FROM ROW(-- EXPECTED_COUNTS)
    THEN RAISE EXCEPTION 'snapshot count mismatch'; END IF;
    IF EXISTS (SELECT FROM expected e WHERE NOT EXISTS (
        SELECT FROM agbot.spatial_revisions r WHERE r.org_id=e.org AND r.layer=e.entity||'s'
    )) THEN RAISE EXCEPTION 'missing tenant revision'; END IF;
    IF EXISTS (SELECT FROM expected e JOIN agbot.fields f ON f.field_id=e.id
               WHERE e.entity='field' AND (e.org <> f.org_id OR NOT ST_Equals(f.boundary,e.geom)))
        OR EXISTS (SELECT FROM expected e JOIN agbot.products p ON p.product_id=e.id
                   WHERE e.entity='product' AND (e.org<>p.org_id OR e.kind<>p.kind
                       OR e.field_id IS DISTINCT FROM p.field_id
                       OR e.geom IS DISTINCT FROM p.footprint)) THEN
        RAISE EXCEPTION 'geometry, kind or owner mismatch';
    END IF;
    PERFORM set_config('agbot.org','',true);
    SET LOCAL ROLE agbot_reader;
    IF EXISTS (SELECT FROM agbot.fields) OR EXISTS (SELECT FROM agbot.products)
       OR EXISTS (SELECT FROM agbot.spatial_revisions) THEN
        RAISE EXCEPTION 'unscoped read succeeded';
    END IF;
    RESET ROLE;
    FOR tenant IN SELECT DISTINCT org FROM expected LOOP
        SELECT array_agg(entity||':'||id ORDER BY entity,id) INTO wanted
        FROM expected WHERE org=tenant;
        PERFORM set_config('agbot.org',tenant,true);
        SET LOCAL ROLE agbot_reader;
        SELECT array_agg(entity||':'||id ORDER BY entity,id) INTO actual FROM (
            SELECT 'field' AS entity, field_id AS id FROM agbot.fields
                WHERE ST_Intersects(boundary,world)
            UNION ALL
            SELECT 'product',product_id FROM agbot.products
                WHERE footprint IS NULL OR ST_Intersects(footprint,world)
        ) records;
        RESET ROLE;
        IF actual IS DISTINCT FROM wanted THEN
            RAISE EXCEPTION 'spatial result differs from SQLite tenant inventory';
        END IF;
    END LOOP;
END $$;

INSERT INTO agbot.refresh_state(generation,refreshed_at,field_count,product_count,source_id,change_id)
SELECT 1,clock_timestamp(),(SELECT count(*) FROM agbot.fields),(SELECT count(*) FROM agbot.products),
       doc->>'source',doc->>'change' FROM decoded WHERE doc->>'entity'='source'
ON CONFLICT (singleton) DO UPDATE
    SET generation=agbot.refresh_state.generation+1,
        refreshed_at=EXCLUDED.refreshed_at,
        source_id=EXCLUDED.source_id, change_id=EXCLUDED.change_id,
        field_count=EXCLUDED.field_count,
        product_count=EXCLUDED.product_count;
