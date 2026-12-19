import type { LayerKind } from "../../web/gis/observations";
import {
  atlasLink,
  atlasPin,
  readAtlasPin,
  changeTileTemplate,
  observationLayers,
} from "../../web/gis/client.mjs";
import { createRoot } from "react-dom/client";
import { useEffect, useState, useMemo, useRef } from "react";
import { ZoneExports, ZoneSummary, coverage } from "./Zone";
import { SavedZones } from "./SavedZones";
import { CloudInspector } from "./CloudInspector";
import { FieldMap } from "./FieldMap";
import {
  request,
  position,
  timeline,
  activeZones,
  playbackFrames,
  type Saved,
  type Field,
  type Observation,
  type Point,
} from "./history";
import "./style.css";
import { fusionForSelection } from "./fusion";
import { download } from "./export";
import { ContextPanel } from "./ContextPanel";
import { SeasonPanel } from "./SeasonPanel";
import { useHistory } from "./useHistory";

const layers = Object.keys(observationLayers) as LayerKind[];
const family: Record<string, string> = {
  drone: "Drone",
  landsat: "Landsat",
  sentinel2: "Sentinel-2",
  hls: "HLS",
  modis: "MODIS",
  unknown: "Other",
  fused: "Fused",
};
const color: Record<string, string> = {
  drone: "#965086",
  landsat: "#b6602f",
  sentinel2: "#077962",
  hls: "#685aba",
  modis: "#31679c",
};
const date = (row: Observation) =>
  new Date(row.acquired_at).toISOString().slice(0, 10);
const value = (r: Observation) =>
  r.value?.toFixed(3) ??
  (
    {
      no_centers: "No pixel centers",
      zone_too_large: "Try a smaller zone",
      nodata: "Quality gap",
      outside_grid: "Outside raster",
      unavailable: "Unavailable",
      unsampled: "—",
    } as Record<string, string>
  )[r.status];

function Trend({
  rows,
  select,
  domain,
}: {
  rows: Observation[];
  select: (id: string) => void;
  domain: number[];
}) {
  const valid = rows.filter((r) => r.value !== null);
  if (!valid.length) return <p>No usable readings for the loaded dates.</p>;
  const low = Math.min(domain[0], ...valid.map((r) => r.value!)),
    high = Math.max(domain[1], ...valid.map((r) => r.value!));
  return (
    <>
      <svg viewBox="0 0 280 112" aria-label="Observations over time" role="img">
        {[low, (high + low) / 2, high].map((v, i) => (
          <g key={i}>
            <text x="0" y={102 - i * 45} fontSize="10" fill="#556960">
              {+v.toFixed(2)}
            </text>
            <path d={`M30 ${98 - i * 45}h242`} stroke="#dce3de" />
          </g>
        ))}
        {valid.map((r) => (
          <circle
            key={r.product_id}
            onClick={() => select(r.product_id)}
            cx={34 + position(rows, r) * 232}
            cy={98 - ((r.value! - low) / (high - low)) * 90}
            r="4.5"
            fill={color[r.source] ?? "#526360"}
            stroke="white"
          >
            <title>
              {date(r)} · {family[r.source]} · {value(r)}
            </title>
          </circle>
        ))}
      </svg>
      <div className="line">
        <small>{date(rows[0])}</small>
        <small>{date(rows.at(-1)!)}</small>
      </div>
    </>
  );
}

function Workspace({ field }: { field: Field }) {
  const [kind, setKind] = useState<LayerKind>("ndvi"),
    [point, setPoint] = useState<Point | undefined>(() =>
      readAtlasPin(new URL(location.href), field.field_id),
    ),
    [selection, select] = useState("");
  function pick(next?: Point) {
    setPoint(next);
    history.replaceState(
      null,
      "",
      next
        ? atlasPin(field.field_id, { lat: next[1], lon: next[0] })
        : atlasLink(field.field_id),
    );
  }
  const [draft, setDraft] = useState<Point[]>();
  const [zone, setZone] = useState<Point[]>();
  const unit = observationLayers[kind].unit;
  const suffix = unit === "1" ? "" : " " + unit;
  const inspecting = !!point || !!zone;
  const [source, filter] = useState(""),
    [start, from] = useState(""),
    [end, through] = useState("");
  const [opacity, fade] = useState(94),
    [compare, mark] = useState(""),
    [showA, toggle] = useState(false);
  const { page, boundary, busy, error, retry, loadMore, loadBatch, reset } =
    useHistory(field.field_id, kind, source, start, end, point, zone);
  const all = page?.observations ?? [];
  const rows = useMemo(
    () => timeline(page?.observations ?? [], source, start, end),
    [page?.observations, source, start, end],
  );
  const inspector = useRef<HTMLElement>(null);
  const current = rows.find((r) => r.product_id === selection) ?? rows.at(-1);
  const a = rows.find((r) => r.product_id === compare);
  const [mode, view] = useState<"single" | "swipe" | "change">("single");
  const [fused, fusion] = useState(false);
  const pairing = a && current && a !== current;
  const heat = pairing && mode === "change";
  const swipe = pairing && mode === "swipe";
  const scale = heat ? page?.change : page;
  const active = showA && a && !heat && !swipe ? a : current;
  const signal = page?.screening?.find(
    (s) => s.source_id === active?.source_id && s.grid_id === active?.grid_id,
  )?.signal;
  const analysis = useMemo(
    () => (inspecting ? fusionForSelection(rows, page?.fusion) : undefined),
    [rows, inspecting, page?.fusion],
  );
  const result = analysis?.evidence;
  const byId = new Map(rows.map((row) => [row.product_id, row]));
  const merged =
    fused && result?.daily.length
      ? result.daily.map((d) => ({
          ...byId.get(d.products[0])!,
          acquired_at: d.day,
          value: d.value,
          source: "fused",
          contributors: [
            ...new Set(d.products.map((id) => byId.get(id)!.source_id)),
          ].join(" · "),
        }))
      : undefined;
  const [saved, setSaved] = useState<Saved[]>([]);
  const [showZones, setShowZones] = useState(false);
  const [boundaryVisible, setBoundaryVisible] = useState(true);
  const zones = useMemo(() => activeZones(saved), [saved]);
  const [frame, setFrame] = useState<"loading" | "ready" | "failed">("loading");
  const [playing, play] = useState(false);
  const [interval, speed] = useState(1200);
  const frames = useMemo(
    () => playbackFrames(rows, mode === "single" ? undefined : a?.product_id),
    [rows, mode, a],
  );
  const frameIndex = frames.indexOf(current?.product_id ?? "");
  const canPlay =
    frames.length >= 2 &&
    !busy &&
    !error &&
    !draft &&
    frame !== "failed" &&
    opacity > 0;
  useEffect(() => {
    const pause = () => {
      if (document.hidden) play(false);
    };
    document.addEventListener("visibilitychange", pause);
    return () => document.removeEventListener("visibilitychange", pause);
  }, []);
  useEffect(() => {
    if (!playing) return;
    if (!canPlay || frameIndex < 0 || frameIndex === frames.length - 1) {
      play(false);
      return;
    }
    if (frame !== "ready") return;
    const timer = window.setTimeout(
      () => select(frames[frameIndex + 1]),
      interval,
    );
    return () => window.clearTimeout(timer);
  }, [playing, canPlay, frames, frameIndex, frame, interval]);
  function choose(id: string) {
    play(false);
    select(id);
    toggle(false);
  }
  useEffect(() => {
    if (mode !== "single") inspector.current?.scrollTo(0, 0);
  }, [mode]);
  const index = current ? rows.indexOf(current) : 0;
  return (
    <main>
      <aside className="tools">
        <h2>Layers</h2>
        {layers.map((key) => (
          <button
            key={key}
            aria-pressed={kind === key}
            onClick={() => {
              if (kind !== key) {
                setKind(key);
                view("single");
                reset();
                choose("");
                mark("");
                filter("");
              }
            }}
          >
            <strong>{key.toUpperCase()}</strong> {observationLayers[key].label}
            {observationLayers[key].unit !== "1" &&
              " · " + observationLayers[key].unit}
          </button>
        ))}
        <label className="line">
          Opacity <b>{opacity}%</b>
        </label>
        <input
          aria-label="Opacity"
          type="range"
          value={opacity}
          onChange={(e) => fade(+e.target.value)}
        />
        <div className="overlays">
          <label>
            <input
              type="checkbox"
              checked={boundaryVisible}
              onChange={(e) => setBoundaryVisible(e.target.checked)}
            />{" "}
            Field outline
          </label>
          <label>
            <input
              type="checkbox"
              disabled={!zones.length}
              checked={showZones && !!zones.length}
              onChange={(e) => setShowZones(e.target.checked)}
            />{" "}
            Active zones ({zones.length})
          </label>
          <CloudInspector
            onOpen={() => play(false)}
            fieldId={field.field_id}
            boundary={boundary}
            point={point}
            rows={point && !busy && !error ? rows : []}
            layer={kind.toUpperCase() + suffix}
            onLocate={(p) => {
              if (zone || draft) {
                window.alert(
                  "Finish or clear the zone before locating a scan.",
                );
                return;
              }
              pick(p);
            }}
          />
        </div>
        <h2>Filter history</h2>
        <label>
          Sensor
          <select
            aria-label="Sensor"
            value={source}
            onChange={(e) => {
              view("single");
              toggle(false);
              mark("");
              reset();
              filter(e.target.value);
            }}
          >
            <option value="">All sources</option>
            {[...new Set([...(page?.sources ?? []), source])]
              .filter(Boolean)
              .map((s) => (
                <option key={s} value={s}>
                  {family[s] ?? s}
                </option>
              ))}
          </select>
        </label>
        <label>
          From
          <input
            type="date"
            value={start}
            max={end}
            onChange={(e) => {
              view("single");
              toggle(false);
              mark("");
              reset();
              from(e.target.value);
            }}
          />
        </label>
        <label>
          Through
          <input
            type="date"
            value={end}
            min={start}
            onChange={(e) => {
              view("single");
              toggle(false);
              mark("");
              reset();
              through(e.target.value);
            }}
          />
        </label>
        <button
          onClick={() => {
            view("single");
            reset();
            choose("");
            mark("");
            from("");
            through("");
            filter("");
          }}
        >
          Reset filters
        </button>
      </aside>
      <section className="center">
        <div className="stage">
          <FieldMap
            boundary={boundary}
            showBoundary={boundaryVisible}
            zones={showZones ? zones : undefined}
            onFrame={setFrame}
            product={active?.product_id}
            swipe={swipe ? a.product_id : undefined}
            change={
              heat
                ? changeTileTemplate(
                    field.field_id,
                    current.product_id,
                    a.product_id,
                  )
                : undefined
            }
            opacity={opacity}
            point={draft ? undefined : point}
            outline={draft ?? zone}
            onPick={(p) => {
              if (draft) {
                if (draft.length < 64) setDraft([...draft, p]);
              } else if (!zone) pick(p);
            }}
          />
          <div className="stamp">
            <strong>
              {heat ? "Δ " : ""}
              {kind.toUpperCase()}
            </strong>{" "}
            ·{" "}
            {swipe
              ? date(a) + " | " + date(current)
              : heat
                ? date(current) + " − " + date(a)
                : active
                  ? date(active) + " · " + family[active.source]
                  : "Field boundary"}
          </div>
          {scale && active && (
            <div className="legend">
              <div
                style={{
                  background:
                    "linear-gradient(90deg," +
                    scale.colors
                      .map((c) => "rgb(" + c.join(",") + ")")
                      .join(",") +
                    ")",
                }}
              />
              <div className="line">
                {scale.domain[0]}
                {heat && <span>0</span>}
                <span>
                  {scale.domain[1]}
                  {suffix}
                </span>
              </div>
            </div>
          )}
        </div>
        <div className="timeline">
          <SavedZones
            fieldId={field.field_id}
            onZones={setSaved}
            zone={zone}
            draft={draft}
            setDraft={setDraft}
            apply={(ring) => {
              pick(undefined);
              setZone(ring);
            }}
          />
          <div className="line">
            <strong>Acquisition timeline</strong>
            <small>
              {rows.length} visible{" "}
              {page?.more ? "· Older records available" : ""}
            </small>
          </div>
          <div className="line">
            <button
              aria-label="Previous date"
              disabled={!index}
              onClick={() => choose(rows[index - 1].product_id)}
            >
              ‹
            </button>
            <input
              type="range"
              aria-label="Acquisition"
              min="0"
              max={Math.max(0, rows.length - 1)}
              disabled={rows.length < 2}
              value={index}
              onChange={(e) => choose(rows[+e.target.value].product_id)}
            />
            <button
              aria-label="Next date"
              disabled={index >= rows.length - 1}
              onClick={() => choose(rows[index + 1].product_id)}
            >
              ›
            </button>
          </div>
          {rows.length > 1 && current && (
            <div className="line comparisons">
              <button
                disabled={!playing && !canPlay}
                aria-pressed={playing}
                onClick={() => {
                  if (playing) {
                    play(false);
                    return;
                  }
                  toggle(false);
                  if (frameIndex < 0 || frameIndex === frames.length - 1)
                    select(frames[0]);
                  play(true);
                }}
              >
                {playing ? "Pause" : "Play dates"}
              </button>
              <select
                aria-label="Time per acquisition"
                value={interval}
                onChange={(e) => speed(Number(e.target.value))}
              >
                <option value={600}>0.6 s</option>
                <option value={1200}>1.2 s</option>
                <option value={2500}>2.5 s</option>
              </select>
              <button
                onClick={() => {
                  play(false);
                  view("single");
                  mark(current.product_id);
                  toggle(false);
                }}
              >
                Set reference
              </button>
              {a && (
                <button
                  onClick={() => {
                    play(false);
                    view("single");
                    toggle(!showA);
                  }}
                  disabled={a === current}
                >
                  {showA ? "Show selected" : "Show reference"} ·{" "}
                  {date(showA ? current : a)}
                </button>
              )}
              {pairing && (
                <>
                  <button
                    aria-pressed={swipe}
                    onClick={() => {
                      play(false);
                      toggle(false);
                      view(swipe ? "single" : "swipe");
                    }}
                  >
                    Swipe maps
                  </button>
                  <button
                    aria-pressed={heat}
                    onClick={() => {
                      play(false);
                      toggle(false);
                      view(heat ? "single" : "change");
                    }}
                  >
                    Change map
                  </button>
                  <button
                    onClick={() => {
                      play(false);
                      view("single");
                      toggle(false);
                      mark("");
                    }}
                  >
                    Clear reference
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      </section>
      <aside
        ref={inspector}
        className="details"
        key={draft ? "draft" : zone ? "zone" : "pixel"}
      >
        {draft ? (
          <>
            <h2>Draw a zone</h2>
            <p>
              Mark corners in order. Keep all edges inside the field and avoid
              crossing lines. Select Analyze zone to calculate the history.
            </p>
          </>
        ) : (
          <>
            <div className="line">
              <h2>{zone ? "Zone inspector" : "Pixel inspector"}</h2>
              {point && <button onClick={() => pick(undefined)}>Clear</button>}
            </div>
            {zone ? (
              <strong>
                {page?.area_ha != null
                  ? "≈ " + page.area_ha.toFixed(3) + " ha · "
                  : ""}
                {zone.length} corners
              </strong>
            ) : point ? (
              <code>
                {point[1].toFixed(5)}, {point[0].toFixed(5)}
              </code>
            ) : (
              <p>Select a point inside the field to inspect its history.</p>
            )}
            {busy && <p role="status">Reading observations…</p>}
            {error && (
              <p role="alert">
                {error} <button onClick={retry}>Retry</button>
              </p>
            )}
            {!busy && !error && !active && (
              <p>
                {start && end && start > end
                  ? "Check the date range."
                  : all.length || source || start || end
                    ? "No matches for these filters."
                    : "No accepted " +
                      kind.toUpperCase() +
                      " images for this field yet."}
              </p>
            )}
            {active && (
              <>
                <div className="reading">
                  {inspecting ? value(active) : date(active)}{" "}
                  <small>
                    {(swipe || heat) && "Selected "}
                    {zone && "Mean "}
                    {inspecting && kind.toUpperCase()}
                    {inspecting && suffix ? " · " + unit : ""}
                  </small>
                </div>
                {(heat || swipe) && pairing && (
                  <div className="delta">
                    <b>{heat ? "Raw change" : "Reference → selected"}</b>
                    <p>
                      {date(a)} · {family[a.source]} → {date(current)} ·{" "}
                      {family[current.source]}
                    </p>
                    {inspecting && (
                      <strong>
                        {zone ? "Difference of means" : "Pixel difference"}{" "}
                        {a.value == null || current.value == null
                          ? "unavailable"
                          : (current.value - a.value).toFixed(3) + suffix}
                      </strong>
                    )}
                    {heat && (
                      <p>
                        Orange decreases · blue increases. Clear areas lack
                        paired pixels.
                      </p>
                    )}
                    {(a.source_id !== current.source_id ||
                      a.grid_id !== current.grid_id ||
                      a.gsd_m_per_px !== current.gsd_m_per_px) && (
                      <p>
                        Different sensors or grids can affect the raw
                        difference.
                      </p>
                    )}
                  </div>
                )}
                {zone && <ZoneSummary row={active} />}
                <dl>
                  <dt>Sensor</dt>
                  <dd>{family[active.source]}</dd>
                  <dt>Resolution</dt>
                  <dd>
                    {active.gsd_m_per_px
                      ? active.gsd_m_per_px + " m"
                      : "Unknown"}
                  </dd>
                  <dt>Product confidence</dt>
                  <dd>
                    {active.confidence == null
                      ? "Unknown"
                      : Math.round(active.confidence * 100) + "%"}
                  </dd>
                </dl>
                <details>
                  <summary>Source details</summary>
                  <p>
                    {active.scene_id} · {active.source_id}
                  </p>
                  <code>{active.product_id}</code>
                </details>
                {inspecting && page && !busy && !error && (
                  <>
                    <ContextPanel
                      key={active.product_id}
                      field={field.field_id}
                      active={active}
                      rows={rows}
                      more={page.more}
                    />
                    <SeasonPanel rows={rows} kind={kind} more={page.more} />
                    {signal && (
                      <div className="fusion">
                        <strong>
                          {zone ? "Zone" : "Pixel"} NDVI · {signal.status}
                        </strong>
                        <p>
                          Latest in range ·{" "}
                          {signal.latest_day ?? "No valid date"} ·{" "}
                          {family[active.source]}
                        </p>
                        {signal.delta != null && signal.threshold != null && (
                          <p>
                            Change from baseline {signal.delta.toFixed(3)} ·
                            threshold ±{signal.threshold.toFixed(3)}
                          </p>
                        )}
                        <p>
                          Sampling support is {signal.confidence} across{" "}
                          {signal.days} observed days.
                        </p>
                        {signal.status === "decline" && (
                          <p>
                            Compare recent imagery and scout this area. NDVI
                            cannot identify the cause.
                          </p>
                        )}
                      </div>
                    )}
                    {result &&
                      new Set(rows.map((r) => r.source_id)).size > 1 && (
                        <div className="fusion">
                          <strong>Sensor fusion</strong>
                          <p>
                            {analysis?.engine === "server"
                              ? "Geo Hub analysis"
                              : "Browser analysis"}{" "}
                            · {rows.length} loaded observations
                          </p>
                          {result.daily.length > 0 ? (
                            <>
                              <button onClick={() => fusion(!fused)}>
                                {merged ? "Raw trend" : "Fused trend"}
                              </button>
                              <p>
                                Reference {result.reference} ·{" "}
                                {result.resolution} m
                              </p>
                              {result.fits.map((f) => (
                                <p
                                  key={JSON.stringify([
                                    f.source,
                                    f.resolution,
                                    f.grid,
                                  ])}
                                >
                                  {f.source} · {f.pairs} paired days ·{" "}
                                  {f.accepted
                                    ? "offset " +
                                      f.offset!.toFixed(3) +
                                      " · held-out mean absolute error " +
                                      f.heldOutError!.toFixed(3)
                                    : "excluded"}
                                </p>
                              ))}
                              <p>
                                Statistical alignment for loaded dates only.
                                Maps and observations remain raw.
                              </p>
                              <button
                                onClick={() =>
                                  download(
                                    kind + "-fusion.json",
                                    "application/json",
                                    JSON.stringify({
                                      field: field.field_id,
                                      kind,
                                      point,
                                      zone,
                                      method: "daily_median_offset_v1",
                                      engine: analysis?.engine,
                                      unit,
                                      observations: rows,
                                      ...result,
                                    }),
                                  )
                                }
                              >
                                Export fusion evidence
                              </button>
                            </>
                          ) : (
                            <p>
                              Raw readings only. Alignment needs at least three
                              matched days on aligned grids and a reliable
                              offset.
                            </p>
                          )}
                        </div>
                      )}
                    {merged && (
                      <div className="daily">
                        <b>
                          Fused {kind.toUpperCase()} · {merged.length} days
                        </b>
                        <details>
                          <summary>Daily values</summary>
                          {merged.map((day) => (
                            <button
                              className="line"
                              key={day.product_id}
                              onClick={() => choose(day.product_id)}
                            >
                              <span>
                                {date(day)}
                                <br />
                                <small>{day.contributors}</small>
                              </span>
                              <b>
                                {value(day)}
                                {suffix}
                              </b>
                            </button>
                          ))}
                        </details>
                      </div>
                    )}
                    <Trend
                      rows={merged ?? rows}
                      select={choose}
                      domain={page.domain}
                    />
                    <p>
                      {merged
                        ? "Daily median after alignment. Select a dot to inspect a contributing raw observation."
                        : zone
                          ? "Each dot is the mean of usable pixels. Compare coverage and resolution before interpreting a change."
                          : "Each dot is a native sensor reading. Pixel areas vary. Gaps have no measured value."}
                    </p>
                  </>
                )}
              </>
            )}
            {zone && page?.area_ha != null && !busy && !error && (
              <ZoneExports
                field={field.field_id}
                kind={kind}
                zone={zone}
                rows={rows}
                area={page.area_ha}
              />
            )}
            <h2>Observations</h2>
            {rows
              .slice()
              .reverse()
              .map((r) => (
                <button
                  className="row"
                  key={r.product_id}
                  aria-pressed={active === r}
                  onClick={() => choose(r.product_id)}
                >
                  <i style={{ background: color[r.source] ?? "#526360" }} />
                  {date(r)} <small>{family[r.source]}</small>
                  <span className="observed">
                    <b>{value(r)}</b>
                    {r.zone && (
                      <small>{coverage(r.zone.valid_fraction)} usable</small>
                    )}
                  </span>
                </button>
              ))}
            {page?.more && !error && (
              <>
                <button disabled={busy} onClick={loadMore}>
                  Load older observations
                </button>
                {point && (
                  <button disabled={busy} onClick={loadBatch}>
                    Load up to 5 older pages
                  </button>
                )}
              </>
            )}
          </>
        )}
      </aside>
    </main>
  );
}

function App() {
  const [fields, setFields] = useState<Field[]>(),
    [field, setField] = useState(
      new URLSearchParams(location.search).get("field") ?? "",
    ),
    [error, fail] = useState("");
  useEffect(() => {
    const ctrl = new AbortController();
    request<Field[]>("/api/portal/fields", ctrl.signal)
      .then(setFields)
      .catch((e) => fail(e.message));
    return () => ctrl.abort();
  }, []);
  const current = field
    ? fields?.find((f) => f.field_id === field)
    : fields?.[0];
  return (
    <>
      <header>
        <a href="/portal/">
          <span>◈</span> Aruvi Atlas
        </a>
        <span className="subtitle">Field workspace</span>
        {fields?.length ? (
          <select
            aria-label="Field"
            value={current?.field_id ?? ""}
            onChange={(e) => {
              setField(e.target.value);
              history.replaceState(
                null,
                "",
                "?field=" + encodeURIComponent(e.target.value),
              );
            }}
          >
            {!current && <option value="">Choose a field</option>}
            {fields.map((f) => (
              <option key={f.field_id} value={f.field_id}>
                {f.name} {f.season ? "· " + f.season : ""}
              </option>
            ))}
          </select>
        ) : null}
        <a className="back" href="/portal/">
          Farmer portal ↗
        </a>
      </header>
      {current ? (
        <Workspace key={current.field_id} field={current} />
      ) : (
        <section className="empty">
          <h1>Field workspace</h1>
          <p>
            {error ||
              (fields
                ? fields.length
                  ? "Choose an available field."
                  : "Add a field in the farmer portal to get started."
                : "Opening your fields…")}
          </p>
          <a href="/portal/">Open farmer portal →</a>
        </section>
      )}
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
