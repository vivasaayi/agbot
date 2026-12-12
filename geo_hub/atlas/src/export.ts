import type { Observation, Point } from "./history";

function cell(value: string | number | null | undefined) {
  if (value == null) return "";
  if (typeof value === "number") return String(value);
  const safe = /^[\s]*[=+@-]|^[\t\r\n]/.test(value) ? "'" + value : value;
  return '"' + safe.replaceAll('"', '""') + '"';
}

export function observationsCsv(
  field: string,
  kind: string,
  rows: Observation[],
) {
  const header =
    "field_id,index,acquired_at,source,source_id,scene_id,product_id,season_id,resolution_m,product_confidence,status,mean,median,p10,p90,valid_pixels,total_pixels,valid_fraction";
  return (
    [
      header,
      ...rows.map((r) =>
        [
          field,
          kind,
          r.acquired_at,
          r.source,
          r.source_id,
          r.scene_id,
          r.product_id,
          r.season_id,
          r.gsd_m_per_px,
          r.confidence,
          r.status,
          r.value,
          r.zone?.median,
          r.zone?.p10,
          r.zone?.p90,
          r.zone?.valid_pixels,
          r.zone?.total_pixels,
          r.zone?.valid_fraction,
        ]
          .map(cell)
          .join(","),
      ),
    ].join("\r\n") + "\r\n"
  );
}

export function selectionGeoJSON(
  field: string,
  kind: string,
  rows: Observation[],
  zone: Point[],
  area_ha: number,
) {
  return {
    type: "Feature",
    geometry: { type: "Polygon", coordinates: [[...zone, zone[0]]] },
    properties: { field_id: field, index: kind, area_ha, observations: rows },
  };
}

export function download(name: string, mime: string, text: string) {
  const href = URL.createObjectURL(new Blob([text], { type: mime }));
  const link = document.createElement("a");
  link.href = href;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(href), 30000);
}
