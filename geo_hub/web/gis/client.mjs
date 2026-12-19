// @ts-check
// Browser GIS contracts. No DOM, storage, renderer or account dependencies.
// Never forward a portal session to third-party map or asset servers.
/** @param {string} url @param {string} origin @param {string | null | undefined} token */
export function apiAuthorization(url, origin, token) {
  if (!token) return undefined;
  try {
    const target = new URL(url, origin);
    if (target.origin === origin && target.pathname.startsWith("/api/"))
      return `Bearer ${token}`;
  } catch (_) {
    /* Invalid URLs are handled by the caller. */
  }
  return undefined;
}

/** @param {string} input */
export function parseCoordinates(input) {
  const parts = input.trim().split(",");
  if (parts.length !== 2 || parts.some((value) => !value.trim())) return null;
  const [lat, lon] = parts.map(Number);
  return Number.isFinite(lat) &&
    Math.abs(lat) <= 90 &&
    Number.isFinite(lon) &&
    Math.abs(lon) <= 180
    ? { lat, lon }
    : null;
}

/** @param {string} fieldId */
export function atlasLink(fieldId) {
  return "/workspace/atlas/?field=" + encodeURIComponent(fieldId);
}

/** @param {{lat: number, lon: number}} point */
export function explorerPin({ lat, lon }) {
  if (
    !Number.isFinite(lat) ||
    !Number.isFinite(lon) ||
    Math.abs(lat) > 90 ||
    Math.abs(lon) > 180
  )
    throw new RangeError("Invalid field coordinates");
  const point = [lat.toFixed(6), lon.toFixed(6)].join(",");
  return "/#" + new URLSearchParams({ point });
}

/** @param {string} productId */
export function catalogTileTemplate(productId) {
  return `/api/catalog/products/${encodeURIComponent(productId)}/tiles/{z}/{x}/{y}.png`;
}

/** @param {string} fieldId @param {string} selected @param {string} reference */
export function changeTileTemplate(fieldId, selected, reference) {
  const pair = [selected, reference].map(encodeURIComponent).join("/");
  return `/api/portal/fields/${encodeURIComponent(fieldId)}/change/${pair}/{z}/{x}/{y}.png`;
}

// The unit "1" denotes a dimensionless index. Scale limits and color ramps
// come from Geo Hub with each response and must not be inferred from units.
export const observationLayers = Object.freeze({
  ndvi: { label: "Greenness", unit: "1" },
  ndmi: { label: "Moisture", unit: "1" },
  ndwi: { label: "Surface water", unit: "1" },
  mndwi: { label: "Open water", unit: "1" },
  ndre: { label: "Red edge", unit: "1" },
  evi: { label: "Vegetation", unit: "1" },
  lst: { label: "Temperature", unit: "K" },
});

/** @param {string} kind */
export function layerLabel(kind) {
  if (!Object.hasOwn(observationLayers, kind)) return kind;
  const { label, unit } =
    observationLayers[/** @type {keyof typeof observationLayers} */ (kind)];
  return [kind.toUpperCase(), label, ...(unit === "1" ? [] : [unit])].join(
    " · ",
  );
}

/** @param {import("./observations").Point} point */
function checkPoint(point) {
  if (
    !Array.isArray(point) ||
    point.length !== 2 ||
    !Number.isFinite(point[0]) ||
    Math.abs(point[0]) > 180 ||
    !Number.isFinite(point[1]) ||
    Math.abs(point[1]) > 90
  )
    throw new RangeError("Choose a valid longitude and latitude.");
}

/**
 * Encode a catalog list, pixel history or zone summary. Server-side geometry
 * validation remains authoritative for containment, area and topology.
 * @param {import("./observations").ObservationQuery} query
 * @param {{cursor?: string | null, offset?: number}} [page]
 */
export function observationRequest(query, { cursor, offset = 0 } = {}) {
  const { field, kind, source, start, end, point, zone } = query;
  if (
    !field.trim() ||
    field === "." ||
    field === ".." ||
    !Object.hasOwn(observationLayers, kind)
  )
    throw new RangeError("Choose a field and a supported layer.");
  for (const date of [start, end]) {
    if (
      date &&
      (!/^\d{4}-\d\d-\d\d$/.test(date) ||
        !Number.isFinite(Date.parse(date)) ||
        new Date(date).toISOString().slice(0, 10) !== date)
    )
      throw new RangeError("Check the observation date.");
  }
  if (start && end && start > end)
    throw new RangeError("Check the date range.");
  const args = new URLSearchParams({ kind });
  if (source) args.set("source", source);
  if (start) args.set("start", start);
  if (end) args.set("end", end);
  let body;
  if (point) {
    if (zone) throw new RangeError("Choose either a point or a zone.");
    checkPoint(point);
    args.set("latitude", String(point[1]));
    args.set("longitude", String(point[0]));
  } else if (zone) {
    zone.forEach(checkPoint);
    const ring = zone.slice();
    if (ring.length && ring[0].some((value, i) => value !== ring.at(-1)?.[i]))
      ring.push(ring[0]);
    if (ring.length < 4 || ring.length > 65)
      throw new RangeError("Draw 3 to 64 corners.");
    body = JSON.stringify({ ring });
  }
  if (cursor) args.set("cursor", cursor);
  else {
    if (!Number.isSafeInteger(offset) || offset < 0)
      throw new RangeError("Invalid page offset.");
    args.set("offset", String(offset));
  }
  return {
    path:
      "/api/portal/fields/" +
      encodeURIComponent(field) +
      "/observations?" +
      args,
    body,
  };
}

/**
 * Continue only the same selection. The calling surface supplies its own
 * authorized, cancellable transport. Never conflate per-page fits with a fit
 * over all loaded dates.
 * @param {import("./observations").ObservationQuery} query
 * @param {number} pages
 * @param {(path: string, body?: string) => Promise<import("./observations").Page>} read
 * @param {import("./observations").ObservationHistory} [previous]
 * @returns {Promise<import("./observations").ObservationHistory>}
 */
export async function loadObservations(query, pages, read, previous) {
  if (!Number.isSafeInteger(pages) || pages < 1)
    throw new RangeError("Invalid page count.");
  const key = JSON.stringify(query);
  let history =
    previous?.key === key && previous.pageCount <= pages ? previous : undefined;
  while (!history || (history.page.more && history.pageCount < pages)) {
    const prior = history?.page;
    const cursor = prior?.next_cursor;
    const { path, body } = observationRequest(query, {
      cursor,
      offset: prior?.observations.length,
    });
    const data = await read(path, body);
    // Older servers did not echo point coordinates. Allow a tiny tolerance
    // for a JSON round-trip, less than one millimeter in WGS84 degrees.
    const pinMismatch =
      data.point !== undefined &&
      (query.point
        ? !data.point ||
          query.point.some(
            (v, i) => !(Math.abs((data.point?.[i] ?? NaN) - v) < 1e-9),
          )
        : data.point !== null);
    if (
      pinMismatch ||
      data.field_id !== query.field ||
      data.kind !== query.kind ||
      !Array.isArray(data.observations)
    )
      throw new Error("Observation response does not match this selection.");
    if (
      data.more &&
      (!data.observations.length || (cursor && cursor === data.next_cursor))
    )
      throw new Error("Observation cursor did not advance.");
    history = {
      key,
      pageCount: (history?.pageCount ?? 0) + 1,
      page: prior
        ? {
            ...data,
            observations: [...prior.observations, ...data.observations],
            fusion: undefined,
            screening: undefined,
          }
        : data,
    };
  }
  // A newly sampled point should not move the map back to the field extent.
  const previousPage = previous?.page;
  if (
    previousPage?.field_id === query.field &&
    previousPage.boundary !== history.page.boundary &&
    JSON.stringify(previousPage.boundary) ===
      JSON.stringify(history.page.boundary)
  ) {
    return {
      ...history,
      page: { ...history.page, boundary: previousPage.boundary },
    };
  }
  return history;
}

/** Keep coordinates out of initial page requests and preserve the native
 * sample location, including for high-resolution drone products.
 * @param {string} field @param {{lat:number, lon:number}} pin
 */
export function atlasPin(field, { lat, lon }) {
  if (!field.trim()) throw new RangeError("Choose a field.");
  checkPoint([lon, lat]);
  return atlasLink(field) + "#point=" + lat + "," + lon;
}

/** Only restore a pin for an explicitly selected, authorized field.
 * Geo Hub validates the actual boundary before reading any raster.
 * @param {URL} url @param {string} field
 * @returns {import("./observations").Point | undefined}
 */
export function readAtlasPin(url, field) {
  const fields = url.searchParams.getAll("field");
  const pins = new URLSearchParams(url.hash.slice(1)).getAll("point");
  if (!field || fields.length !== 1 || fields[0] !== field || pins.length !== 1)
    return;
  if (!pins[0].split(",").every((s) => /^-?\d+(?:\.\d+)?(?:e-?\d+)?$/i.test(s)))
    return;
  const pin = parseCoordinates(pins[0]);
  if (pin) return [pin.lon, pin.lat];
}
