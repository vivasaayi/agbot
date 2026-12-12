// Browser GIS contracts. No DOM, storage, renderer or account dependencies.
// Never forward a portal session to third-party map or asset servers.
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

export function atlasLink(fieldId) {
  return "/workspace/atlas/?field=" + encodeURIComponent(fieldId);
}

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

export function catalogTileTemplate(productId) {
  return `/api/catalog/products/${encodeURIComponent(productId)}/tiles/{z}/{x}/{y}.png`;
}

export function changeTileTemplate(fieldId, selected, reference) {
  const pair = [selected, reference].map(encodeURIComponent).join("/");
  return `/api/portal/fields/${encodeURIComponent(fieldId)}/change/${pair}/{z}/{x}/{y}.png`;
}
