// Keep local previews within a predictable memory envelope on mobile.
export const maxBytes = 8 * 1024 * 1024;
export const maxPoints = 200_000;

export function parseCloud(text: string) {
  const invalid = new Error(
    "Expected an ASCII XYZ point cloud from lidar_mapper (1–200,000 points).",
  );
  if (text.length > maxBytes) throw invalid;
  const lines = text.matchAll(/[^\r\n]+/g);
  const header = new Map<string, string>();
  let coordinates: Float32Array | undefined;
  let count = 0;
  for (const [line] of lines) {
    if (line.length > 512) throw invalid;
    const row = line.trim();
    if (!row || row.startsWith("#")) continue;
    const parts = row.split(/\s+/);
    if (!coordinates) {
      const [key, ...value] = parts;
      if (header.has(key)) throw invalid;
      header.set(key, value.join(" "));
      if (header.size > 12) throw invalid;
      if (key !== "DATA") continue;
      const size = Number(header.get("POINTS"));
      if (
        !Number.isSafeInteger(size) ||
        size < 1 ||
        size > maxPoints ||
        header.get("WIDTH") !== String(size) ||
        header.get("HEIGHT") !== "1" ||
        header.get("VERSION") !== "0.7" ||
        header.get("FIELDS") !== "x y z" ||
        header.get("SIZE") !== "4 4 4" ||
        header.get("TYPE") !== "F F F" ||
        header.get("COUNT") !== "1 1 1" ||
        header.get("DATA") !== "ascii"
      )
        throw invalid;
      coordinates = new Float32Array(size * 3);
      continue;
    }
    if (parts.length !== 3 || count >= coordinates.length) throw invalid;
    for (const part of parts) {
      if (!/^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(part)) throw invalid;
      const n = Math.fround(Number(part));
      if (!Number.isFinite(n) || Math.abs(n) > 1e6) throw invalid;
      coordinates[count++] = n;
    }
  }
  if (!coordinates || count !== coordinates.length) throw invalid;
  return coordinates;
}
