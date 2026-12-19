import { useEffect, useRef, useState } from "react";
import { request, type Saved, type Page } from "./history";
import { batchSize, compareZones, type Comparison } from "./zoneScreen";

type Props = {
  fieldId: string;
  zones: Saved[];
  onInspect: (zone: Saved) => void;
};
const messages = {
  persistent:
    "Scout first · Two recent NDVI declines. Check crop stage, irrigation and ground conditions.",
  watch:
    "Watch · NDVI dropped. Compare the next acquisition and inspect the imagery.",
  routine: "No recent decline detected.",
  stale: "Imagery is over 21 days old. Check for newer coverage.",
  insufficient: "Too few comparable days. Check sensor coverage.",
  partial: "Over 64 acquisitions. Inspect a narrower sensor or date range.",
  failed: "Zone unavailable. Check access and try again.",
};
export function ZoneRisk({ fieldId, zones, onInspect }: Props) {
  const active = zones.filter((z) => !z.archived);
  if (!active.length) return null;
  // Clear rankings and abort requests on a field or geometry revision.
  return (
    <ZoneBatch
      key={JSON.stringify([fieldId, active])}
      fieldId={fieldId}
      zones={active}
      onInspect={onInspect}
    />
  );
}
function ZoneBatch({ fieldId, zones, onInspect }: Props) {
  const [offset, setOffset] = useState(0);
  const [results, setResults] = useState<Comparison[]>([]);
  const [busy, setBusy] = useState(false);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  async function run() {
    const ctrl = new AbortController();
    active.current = ctrl;
    setBusy(true);
    setResults([]);
    try {
      const ranked = await compareZones(
        fieldId,
        zones.slice(offset, offset + batchSize),
        (path, body) =>
          request<Page>(
            path,
            AbortSignal.any([ctrl.signal, AbortSignal.timeout(20000)]),
            body,
          ),
        ctrl.signal,
      );
      if (!ctrl.signal.aborted) setResults(ranked);
    } catch (error) {
      if (!ctrl.signal.aborted) throw error;
    } finally {
      if (active.current === ctrl && !ctrl.signal.aborted) setBusy(false);
    }
  }
  return (
    <div className="fusion">
      {zones.length > batchSize && (
        <select
          aria-label="Zone comparison batch"
          value={offset}
          disabled={busy}
          onChange={(e) => {
            setResults([]);
            setOffset(Number(e.target.value));
          }}
        >
          {Array.from(
            { length: Math.ceil(zones.length / batchSize) },
            (_, i) => {
              const start = i * batchSize;
              return (
                <option key={start} value={start}>
                  Zones {start + 1}–{Math.min(start + batchSize, zones.length)}{" "}
                  of {zones.length}
                </option>
              );
            },
          )}
        </select>
      )}
      <button
        type="button"
        onClick={
          busy
            ? () => {
                active.current?.abort();
                setBusy(false);
              }
            : run
        }
      >
        {busy ? "Cancel zone comparison" : "Compare zone health"}
      </button>
      {busy && <p role="status">Reading zone NDVI…</p>}
      {results.length > 0 && (
        <>
          <p>
            Scouting order for this group. NDVI can flag a change but cannot
            establish the cause.
          </p>
          <details>
            <summary>How zones are ranked</summary>
            <p>
              Each zone uses its latest valid NDVI sensor, grid and resolution
              with at least 80% usable area. Daily medians use UTC. Two
              consecutive declines in the last 21 days rank first, followed by a
              single decline. Larger drops rank first within each group.
            </p>
            <p>
              Each reading is compared with the median of at least three earlier
              days in the prior 60 days. A drop must exceed both 0.10 and three
              scaled median absolute deviations. Changing coverage can affect
              the mean.
            </p>
          </details>
          {results.map(({ zone, risk }) => (
            <div key={zone.zone_id}>
              <button type="button" onClick={() => onInspect(zone)}>
                Inspect {zone.name}
              </button>
              <p>{messages[risk.status]}</p>
              {risk.date && (
                <small>
                  {risk.date} · {risk.source} · {risk.resolution} m
                </small>
              )}
              {risk.latest && (
                <details>
                  <summary>NDVI evidence</summary>
                  {[risk.latest, risk.previous].map(
                    (r) =>
                      r && (
                        <p key={r.day}>
                          {r.day} · {r.value.toFixed(3)} vs{" "}
                          {r.baseline.toFixed(3)} over {r.count} prior days ·
                          change {(-r.drop).toFixed(3)} · threshold ±
                          {r.threshold.toFixed(3)}
                        </p>
                      ),
                  )}
                  <code>Grid {risk.grid}</code>
                </details>
              )}
            </div>
          ))}
        </>
      )}
    </div>
  );
}
