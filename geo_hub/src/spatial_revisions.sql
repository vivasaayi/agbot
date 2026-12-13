-- Each revision travels with its SQLite snapshot. Random values distinguish
-- two databases that diverge after a restore at the same transaction count.
CREATE TABLE IF NOT EXISTS spatial_revisions (
    org_id TEXT NOT NULL,
    layer TEXT NOT NULL CHECK(layer IN ('fields','products')),
    revision TEXT NOT NULL,
    PRIMARY KEY(org_id,layer)
) WITHOUT ROWID;

-- Seed existing owners on upgrade, including farm-only catalog owners.
INSERT OR IGNORE INTO spatial_revisions
SELECT owner,layer,hex(randomblob(16)) FROM
    (SELECT owner FROM fields UNION SELECT owner FROM farms)
    CROSS JOIN (SELECT 'fields' AS layer UNION ALL SELECT 'products');

-- Keep tombstones after removals, so even empty search results are checked.
-- SQLite REPLACE may skip DELETE triggers. Check the displaced owner before
-- inserting a row with the same primary key.
CREATE TRIGGER IF NOT EXISTS spatial_field_replace BEFORE INSERT ON fields BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16))
    WHERE org_id=(SELECT owner FROM fields WHERE field_id=NEW.field_id AND owner<>NEW.owner);
END;
CREATE TRIGGER IF NOT EXISTS spatial_field_insert AFTER INSERT ON fields BEGIN
    INSERT INTO spatial_revisions VALUES (NEW.owner,'fields',hex(randomblob(16))),
        (NEW.owner,'products',hex(randomblob(16)))
    ON CONFLICT(org_id,layer) DO UPDATE SET revision=excluded.revision;
END;
CREATE TRIGGER IF NOT EXISTS spatial_field_delete AFTER DELETE ON fields BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16)) WHERE org_id=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS spatial_field_owner AFTER UPDATE OF field_id,owner ON fields
WHEN OLD.field_id IS NOT NEW.field_id OR OLD.owner IS NOT NEW.owner BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16)) WHERE org_id=OLD.owner;
    INSERT INTO spatial_revisions VALUES (NEW.owner,'fields',hex(randomblob(16))),
        (NEW.owner,'products',hex(randomblob(16)))
    ON CONFLICT(org_id,layer) DO UPDATE SET revision=excluded.revision;
END;
CREATE TRIGGER IF NOT EXISTS spatial_field_boundary AFTER UPDATE OF boundary_json ON fields
WHEN OLD.boundary_json IS NOT NEW.boundary_json BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16))
    WHERE org_id=NEW.owner AND layer='fields';
END;

CREATE TRIGGER IF NOT EXISTS spatial_farm_replace BEFORE INSERT ON farms BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16))
    WHERE layer='products' AND org_id=(SELECT owner FROM farms WHERE farm_id=NEW.farm_id AND owner<>NEW.owner);
END;
CREATE TRIGGER IF NOT EXISTS spatial_farm_insert AFTER INSERT ON farms BEGIN
    INSERT INTO spatial_revisions VALUES (NEW.owner,'products',hex(randomblob(16)))
    ON CONFLICT(org_id,layer) DO UPDATE SET revision=excluded.revision;
END;
CREATE TRIGGER IF NOT EXISTS spatial_farm_delete AFTER DELETE ON farms BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16)) WHERE layer='products' AND org_id=OLD.owner;
END;
CREATE TRIGGER IF NOT EXISTS spatial_farm_owner AFTER UPDATE OF farm_id,owner ON farms
WHEN OLD.farm_id IS NOT NEW.farm_id OR OLD.owner IS NOT NEW.owner BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16)) WHERE layer='products' AND org_id=OLD.owner;
    INSERT INTO spatial_revisions VALUES (NEW.owner,'products',hex(randomblob(16)))
    ON CONFLICT(org_id,layer) DO UPDATE SET revision=excluded.revision;
END;

-- Field ownership takes precedence over farm ownership. A dangling field
-- reference must never fall back to the farm.
CREATE VIEW IF NOT EXISTS spatial_product_owners AS
SELECT p.product_id, CASE WHEN p.field_id IS NULL THEN a.owner ELSE f.owner END AS owner
FROM catalog_products p LEFT JOIN fields f ON p.field_id=f.field_id
LEFT JOIN farms a ON p.farm_id=a.farm_id
WHERE p.status IN ('registered','published');

CREATE TRIGGER IF NOT EXISTS spatial_product_replace BEFORE INSERT ON catalog_products BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16)) WHERE layer='products'
        AND org_id=(SELECT owner FROM spatial_product_owners WHERE product_id=NEW.product_id);
END;
CREATE TRIGGER IF NOT EXISTS spatial_product_insert AFTER INSERT ON catalog_products BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16)) WHERE layer='products'
        AND org_id=(SELECT owner FROM spatial_product_owners WHERE product_id=NEW.product_id);
END;
CREATE TRIGGER IF NOT EXISTS spatial_product_delete BEFORE DELETE ON catalog_products BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16)) WHERE layer='products'
        AND org_id=(SELECT owner FROM spatial_product_owners WHERE product_id=OLD.product_id);
END;
CREATE TRIGGER IF NOT EXISTS spatial_product_change AFTER UPDATE OF
    product_id,field_id,farm_id,status,kind,crs,bbox_min_x,bbox_min_y,bbox_max_x,bbox_max_y
    ON catalog_products WHEN OLD.status IN ('registered','published') OR NEW.status IN ('registered','published')
BEGIN
    UPDATE spatial_revisions SET revision=hex(randomblob(16)) WHERE layer='products'
        AND org_id IN (
            CASE WHEN OLD.field_id IS NULL THEN (SELECT owner FROM farms WHERE farm_id=OLD.farm_id)
                 ELSE (SELECT owner FROM fields WHERE field_id=OLD.field_id) END,
            (SELECT owner FROM spatial_product_owners WHERE product_id=NEW.product_id));
END;

-- An inexpensive probe for the scheduled synchronizer. These values are
-- internal to the importer and never exposed to the spatial reader role.
CREATE TABLE IF NOT EXISTS spatial_source (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    source_id TEXT NOT NULL,
    change_id TEXT NOT NULL
);
INSERT OR IGNORE INTO spatial_source VALUES (1,hex(randomblob(16)),hex(randomblob(16)));
CREATE TRIGGER IF NOT EXISTS spatial_new_revision AFTER INSERT ON spatial_revisions BEGIN
    UPDATE spatial_source SET change_id=hex(randomblob(16));
END;
CREATE TRIGGER IF NOT EXISTS spatial_changed_revision AFTER UPDATE ON spatial_revisions BEGIN
    UPDATE spatial_source SET change_id=hex(randomblob(16));
END;
