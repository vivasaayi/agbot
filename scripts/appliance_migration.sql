-- PostgreSQL replacements for the SQLite revision triggers in spatial_revisions.sql.
-- Install only after COPY so the snapshot's revisions survive import verbatim.
CREATE VIEW appliance.spatial_product_owners AS
SELECT p.product_id, CASE WHEN p.field_id IS NULL THEN a.owner ELSE f.owner END AS owner
FROM appliance.catalog_products p LEFT JOIN appliance.fields f ON p.field_id=f.field_id
LEFT JOIN appliance.farms a ON p.farm_id=a.farm_id
WHERE p.status IN ('registered','published');

CREATE FUNCTION appliance.invalidate_owner() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, appliance, pg_temp AS $body$
BEGIN
  IF TG_OP <> 'INSERT' THEN
    UPDATE spatial_revisions SET revision=replace(gen_random_uuid()::text,'-','')
    WHERE org_id=OLD.owner AND (TG_TABLE_NAME='fields' OR layer='products');
  END IF;
  IF TG_OP <> 'DELETE' THEN
    INSERT INTO spatial_revisions(org_id,layer,revision)
    SELECT NEW.owner, l, replace(gen_random_uuid()::text,'-','')
    FROM (VALUES ('fields'),('products')) layers(l)
    WHERE TG_TABLE_NAME='fields' OR l='products'
    ON CONFLICT(org_id,layer) DO UPDATE SET revision=excluded.revision;
  END IF;
  RETURN NULL;
END $body$;

CREATE TRIGGER invalidate_field AFTER INSERT OR DELETE OR UPDATE OF field_id,owner,boundary_json
ON appliance.fields FOR EACH ROW EXECUTE FUNCTION appliance.invalidate_owner();
CREATE TRIGGER invalidate_farm AFTER INSERT OR DELETE OR UPDATE OF farm_id,owner
ON appliance.farms FOR EACH ROW EXECUTE FUNCTION appliance.invalidate_owner();

CREATE FUNCTION appliance.invalidate_product() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, appliance, pg_temp AS $body$
BEGIN
  IF TG_OP <> 'INSERT' AND OLD.status IN ('registered','published') THEN
    UPDATE spatial_revisions SET revision=replace(gen_random_uuid()::text,'-','')
    WHERE layer='products' AND org_id=CASE WHEN OLD.field_id IS NULL
      THEN (SELECT owner FROM farms WHERE farm_id=OLD.farm_id)
      ELSE (SELECT owner FROM fields WHERE field_id=OLD.field_id) END;
  END IF;
  IF TG_OP <> 'DELETE' THEN
    UPDATE spatial_revisions SET revision=replace(gen_random_uuid()::text,'-','')
    WHERE layer='products' AND org_id=(
      SELECT owner FROM spatial_product_owners WHERE product_id=NEW.product_id
    );
  END IF;
  RETURN NULL;
END $body$;

CREATE TRIGGER invalidate_product AFTER INSERT OR DELETE OR UPDATE OF
product_id,field_id,farm_id,status,kind,crs,bbox_min_x,bbox_min_y,bbox_max_x,bbox_max_y
ON appliance.catalog_products FOR EACH ROW EXECUTE FUNCTION appliance.invalidate_product();

CREATE FUNCTION appliance.invalidate_source() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, appliance, pg_temp AS $body$
BEGIN
  UPDATE spatial_source SET change_id=replace(gen_random_uuid()::text,'-','');
  RETURN NULL;
END $body$;
CREATE TRIGGER invalidate_source AFTER INSERT OR UPDATE OR DELETE ON appliance.spatial_revisions
FOR EACH STATEMENT EXECUTE FUNCTION appliance.invalidate_source();

-- The application stores timestamp strings and JSON arrays in both backends.
CREATE FUNCTION appliance.datetime(value text) RETURNS text
LANGUAGE sql STABLE STRICT AS $$
  SELECT to_char(value::timestamptz AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS')
$$;
CREATE FUNCTION appliance.julianday(value text) RETURNS double precision
LANGUAGE plpgsql STABLE STRICT AS $$
BEGIN
  RETURN extract(epoch FROM value::timestamptz)::double precision / 86400 + 2440587.5;
EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN RETURN NULL;
END $$;
CREATE FUNCTION appliance.json_each(payload text) RETURNS TABLE(key bigint, value text)
LANGUAGE sql IMMUTABLE STRICT AS $$
  SELECT ordinality-1, item FROM jsonb_array_elements_text(payload::jsonb)
  WITH ORDINALITY AS entry(item, ordinality)
$$;

-- These lists use insertion order to break ties within one timestamp.
ALTER TABLE appliance.cms_content_versions ADD COLUMN rowid bigint GENERATED ALWAYS AS IDENTITY;
ALTER TABLE appliance.collab_messages ADD COLUMN rowid bigint GENERATED ALWAYS AS IDENTITY;
ALTER TABLE appliance.copilot_turns ADD COLUMN rowid bigint GENERATED ALWAYS AS IDENTITY;
