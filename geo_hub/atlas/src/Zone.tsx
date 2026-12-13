import type { LayerKind } from "../../web/gis/observations";
import type { Observation, Point } from "./history";

export type DrawingProps = {
  archived?: boolean;
  draft?: Point[];
  zone?: Point[];
  setDraft: (points?: Point[]) => void;
  apply: (points?: Point[]) => void;
};
export function ZoneTools({
  draft,
  zone,
  setDraft,
  apply,
  archived,
}: DrawingProps) {
  if (draft)
    return (
      <div className="drawing">
        <span role="status">
          {draft.length < 3
            ? "Tap at least 3 corners inside the field."
            : draft.length + " of 64 corners. Add another or analyze."}
        </span>
        <div className="line">
          <button
            disabled={!draft.length}
            onClick={() => setDraft(draft.slice(0, -1))}
          >
            Undo corner
          </button>
          <button onClick={() => setDraft()}>Cancel</button>
          <button
            disabled={draft.length < 3}
            className="analyze"
            onClick={() => {
              apply(draft);
              setDraft();
            }}
          >
            Analyze zone
          </button>
        </div>
      </div>
    );
  return (
    <div className="drawing line">
      <button disabled={archived} onClick={() => setDraft(zone ?? [])}>
        {zone ? "Edit zone" : "Draw zone"}
      </button>
      {zone ? (
        <button onClick={() => apply()}>Clear zone</button>
      ) : (
        <small>Compare an area over time</small>
      )}
    </div>
  );
}

export function coverage(fraction: number | null) {
  if (fraction === null) return "—";
  if (fraction > 0 && fraction < 0.01) return "<1%";
  if (fraction < 1 && fraction > 0.99) return ">99%";
  return Math.round(fraction * 100) + "%";
}

export function ZoneSummary({ row }: { row: Observation }) {
  const stats = row.zone;
  if (!stats) return null;
  return (
    <section className="zone-summary">
      <div className="line">
        <strong>Usable coverage</strong>
        <b>{coverage(stats.valid_fraction)}</b>
      </div>
      <progress
        aria-label="Usable coverage"
        max={1}
        value={stats.valid_fraction ?? 0}
      />
      <small>
        {stats.valid_pixels} of {stats.total_pixels} pixel centers
      </small>
      {stats.median !== null && (
        <dl>
          <dt>Median</dt>
          <dd>{stats.median.toFixed(3)}</dd>
          <dt>10th–90th percentile</dt>
          <dd>
            {stats.p10?.toFixed(3)} – {stats.p90?.toFixed(3)}
          </dd>
        </dl>
      )}
      {stats.total_pixels === 0 ? (
        <p>No pixel centers here. Try a larger zone.</p>
      ) : (
        stats.valid_fraction !== 1 && (
          <p>Missing or masked cells are excluded from the mean.</p>
        )
      )}
    </section>
  );
}

import { download, observationsCsv, selectionGeoJSON } from "./export";
export function ZoneExports({
  field,
  kind,
  rows,
  zone,
  area,
}: {
  field: string;
  kind: LayerKind;
  rows: Observation[];
  zone: Point[];
  area: number;
}) {
  return (
    <div className="exports">
      <small>Export {rows.length} loaded observations</small>
      <div className="line">
        <button
          onClick={() =>
            download(
              kind + "-zone.csv",
              "text/csv;charset=utf-8",
              observationsCsv(field, kind, rows),
            )
          }
        >
          Download CSV
        </button>
        <button
          onClick={() =>
            download(
              kind + "-zone.geojson",
              "application/geo+json",
              JSON.stringify(selectionGeoJSON(field, kind, rows, zone, area)),
            )
          }
        >
          Save GeoJSON
        </button>
      </div>
    </div>
  );
}
