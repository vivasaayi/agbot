BEGIN;
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE TEMP TABLE raw (payload text);
COPY raw FROM STDIN;
-- INPUT_ROWS
\.
CREATE TEMP TABLE expected AS
SELECT doc->>'id' AS id, doc->>'org' AS org, doc->'boundary' AS boundary
FROM (SELECT convert_from(decode(payload,'base64'),'UTF8')::jsonb doc FROM raw) src;
CREATE TABLE field_projection (
    id text PRIMARY KEY,
    org text NOT NULL,
    boundary geometry(Polygon,4326) NOT NULL CHECK (ST_IsValid(boundary) AND NOT ST_IsEmpty(boundary))
);
INSERT INTO field_projection SELECT id,org,ST_GeomFromGeoJSON(boundary) FROM expected;
CREATE INDEX ON field_projection USING gist(boundary);
CREATE INDEX ON field_projection(org);
CREATE ROLE field_reader NOLOGIN;
GRANT SELECT ON field_projection TO field_reader;
ALTER TABLE field_projection ENABLE ROW LEVEL SECURITY;
CREATE POLICY by_owner ON field_projection FOR SELECT TO field_reader
    USING (org = current_setting('agbot.org',true));

-- Verify spatial and tenant parity for every owner, including overlapping farms.
DO $$
DECLARE
    tenant text;
    wanted text[];
    actual text[];
BEGIN
    IF EXISTS (SELECT FROM expected e JOIN field_projection p USING(id)
        WHERE e.org <> p.org OR NOT ST_Equals(p.boundary,ST_GeomFromGeoJSON(e.boundary))) THEN
        RAISE EXCEPTION 'geometry or owner mismatch';
    END IF;
    SET LOCAL ROLE field_reader;
    IF EXISTS (SELECT FROM field_projection) THEN
        RAISE EXCEPTION 'unscoped read succeeded';
    END IF;
    RESET ROLE;
    FOR tenant IN SELECT DISTINCT org FROM expected LOOP
        SELECT array_agg(id ORDER BY id) INTO wanted FROM expected WHERE org=tenant;
        PERFORM set_config('agbot.org',tenant,true);
        SET LOCAL ROLE field_reader;
        SELECT array_agg(id ORDER BY id) INTO actual FROM field_projection
        WHERE ST_Intersects(boundary,ST_MakeEnvelope(-180,-90,180,90,4326));
        RESET ROLE;
        IF actual IS DISTINCT FROM wanted THEN
            RAISE EXCEPTION 'spatial result differs from SQLite tenant inventory';
        END IF;
    END LOOP;
END $$;
SELECT count(*),count(DISTINCT org) FROM field_projection;
ROLLBACK;
