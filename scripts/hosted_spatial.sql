-- Build on a verified application schema, separate from the old projection.
-- Reader views enforce the request's authenticated tenant on every query.
CREATE SCHEMA hosted;
REVOKE ALL ON SCHEMA hosted FROM PUBLIC;
CREATE FUNCTION hosted.boundary(raw text) RETURNS public.geometry
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path=pg_catalog,public AS $$
DECLARE
  shape jsonb := raw::jsonb;
  line geometry;
BEGIN
  IF shape->>'type' IN ('Polygon','MultiPolygon') THEN
    RETURN ST_SetSRID(ST_GeomFromGeoJSON(shape),4326);
  END IF;
  IF shape->>'crs'='EPSG:4326' AND NOT shape ? 'type' THEN
    SELECT ST_MakeLine(ST_MakePoint((p->>'longitude')::float8,(p->>'latitude')::float8)
                       ORDER BY i) INTO line
      FROM jsonb_array_elements(shape->'coordinates') WITH ORDINALITY AS points(p,i);
    IF NOT ST_IsClosed(line) THEN line:=ST_AddPoint(line,ST_StartPoint(line)); END IF;
    RETURN ST_SetSRID(ST_MakePolygon(line),4326);
  END IF;
  RAISE EXCEPTION 'Unsupported field geometry';
END $$;
CREATE INDEX hosted_boundary ON appliance.fields USING gist(hosted.boundary(boundary_json));
CREATE VIEW hosted.fields WITH (security_barrier=true) AS
  SELECT field_id, owner AS org_id, hosted.boundary(boundary_json) AS boundary
  FROM appliance.fields WHERE owner=current_setting('agbot.org',true);
CREATE VIEW hosted.products WITH (security_barrier=true) AS
  SELECT p.product_id, o.owner AS org_id,
    CASE WHEN upper(replace(coalesce(p.crs,''),' ','')) IN ('','EPSG:4326','OGC:CRS84','CRS84','WGS84')
      AND p.bbox_min_x BETWEEN -180 AND p.bbox_max_x AND p.bbox_max_x<=180
      AND p.bbox_min_y BETWEEN -90 AND p.bbox_max_y AND p.bbox_max_y<=90
      THEN public.ST_MakeEnvelope(p.bbox_min_x,p.bbox_min_y,p.bbox_max_x,p.bbox_max_y,4326)
    END AS footprint
  FROM appliance.catalog_products p JOIN appliance.spatial_product_owners o USING(product_id)
  WHERE o.owner=current_setting('agbot.org',true);
CREATE VIEW hosted.spatial_revisions WITH (security_barrier=true) AS
  SELECT * FROM appliance.spatial_revisions WHERE org_id=current_setting('agbot.org',true);
GRANT USAGE ON SCHEMA hosted TO agbot_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA hosted TO agbot_reader;

CREATE VIEW hosted.pending_ndvi WITH (security_barrier=true) AS
 SELECT p.product_id,p.field_id,p.path,p.temporal_start,p.source_id,p.gsd_m_per_px,p.checksum_sha256
 FROM appliance.catalog_products p JOIN appliance.fields f ON p.field_id=f.field_id
 JOIN raster.principals t ON t.org_id=f.owner AND t.login=session_user
 WHERE p.kind='ndvi' AND p.level='l2' AND p.status IN ('registered','published')
 AND NOT EXISTS (SELECT FROM raster.assets a WHERE a.org_id=t.org_id AND a.product_id=p.product_id);
GRANT USAGE ON SCHEMA hosted TO raster_loader;
GRANT SELECT ON hosted.pending_ndvi TO raster_loader;
