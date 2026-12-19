import { useMemo, useEffect, useRef, useState } from "react";
import { maxBytes, parseCloud } from "./cloud";

import { geometry, type Point } from "./history";
import { referenceScan, sampleScan, droneAtScan } from "./cloudGeo";

type Placement = {
  rows: import("./history").Observation[];
  layer: string;
  boundary: unknown;
  fieldId: string;
  point?: Point;
  onLocate: (point: Point) => void;
};

function ScanPlacement({
  file,
  rows,
  layer,
  points,
  boundary,
  fieldId,
  point,
  onLocate,
}: Placement & { file: File; points: Float32Array }) {
  const [metadata, select] = useState<File>();
  const [loaded, save] = useState<{ file: File; raw: unknown; hash: string }>();
  const [error, fail] = useState("");
  useEffect(() => {
    if (!metadata) return;
    let cancel = false;
    async function bind(sidecar: File) {
      if (sidecar.size > 16384)
        throw Error("Choose a JSON sidecar up to 16 KiB.");
      const raw: unknown = JSON.parse(await sidecar.text());
      if (!crypto.subtle)
        throw Error("Checksum verification requires HTTPS or localhost.");
      const bytes = await crypto.subtle.digest(
        "SHA-256",
        await file.arrayBuffer(),
      );
      const hash = Array.from(new Uint8Array(bytes), (b) =>
        b.toString(16).padStart(2, "0"),
      ).join("");
      if (!cancel) save({ file: sidecar, raw, hash });
    }
    bind(metadata).catch((e) => {
      if (!cancel)
        fail(e instanceof SyntaxError ? "Invalid JSON sidecar." : e.message);
    });
    return () => {
      cancel = true;
    };
  }, [file, metadata]);
  const result = useMemo(() => {
    if (!loaded || loaded.file !== metadata) return;
    try {
      const ref = referenceScan(
        loaded.raw,
        fieldId,
        loaded.hash,
        geometry(boundary),
      );
      return { ref, hit: point ? sampleScan(ref, points, point) : null };
    } catch (e) {
      return {
        error: e instanceof Error ? e.message : "Invalid scan reference.",
      };
    }
  }, [boundary, loaded, metadata, point, fieldId, points]);
  const anchor = result?.ref;
  const drone =
    result?.hit && anchor ? droneAtScan(rows, anchor.time) : undefined;
  return (
    <div>
      <label>
        Scan georeference JSON
        <input
          aria-label="Scan georeference JSON"
          type="file"
          accept=".json"
          onChange={(e) => {
            const next = e.currentTarget.files?.[0];
            if (next) {
              fail("");
              save(undefined);
              select(next);
            }
            e.currentTarget.value = "";
          }}
        />
      </label>
      {(error || result?.error) && <p role="alert">{error || result?.error}</p>}
      {result?.ref && (
        <>
          <p>
            Scan origin · {result.ref.origin[1].toFixed(6)},{" "}
            {result.ref.origin[0].toFixed(6)} · {result.ref.time}
          </p>
          <p>
            {!point
              ? "Select a map pin before opening the scan to compare elevation."
              : result.hit
                ? "Nearest return at this pin · " +
                  result.hit.height.toFixed(2) +
                  " m above the WGS84 ellipsoid · " +
                  result.hit.distance.toFixed(2) +
                  " m horizontal offset"
                : "No eligible return within 1 m of this pin."}
          </p>
          {result.hit &&
            (drone ? (
              <p>
                Drone {layer} at pin · {drone.row.value!.toFixed(3)} ·{" "}
                {drone.row.gsd_m_per_px} m pixel
                <br />
                {drone.row.source_id} · {drone.row.acquired_at} ·{" "}
                {drone.minutes.toFixed(1)} min apart
              </p>
            ) : (
              <p>No valid drone pixel within one hour in the loaded imagery.</p>
            ))}
          <small>
            Local approximation within 500 m of the scan origin. A return may
            come from ground or vegetation. Verify alignment and imagery dates
            independently.
          </small>
          <div>
            <button onClick={() => anchor && onLocate(anchor.origin)}>
              Locate scan origin
            </button>
          </div>
        </>
      )}
    </div>
  );
}

export function CloudInspector({
  onOpen,
  ...placement
}: Placement & { onOpen: () => void }) {
  const [scanData, store] = useState<{ file: File; points: Float32Array }>();
  const dialog = useRef<HTMLDialogElement>(null);
  const preview = useRef<HTMLDivElement>(null);
  const [file, open] = useState<File>();
  const [error, fail] = useState("");
  const [details, describe] = useState("");
  useEffect(() => {
    if (!file || !preview.current) return;
    const root = preview.current;
    let cancel = false;
    let dispose: (() => void) | undefined;
    async function inspect(selected: File) {
      fail("");
      describe("Opening local scan…");
      if (selected.size > maxBytes) throw Error("Choose a scan up to 8 MiB.");
      const text = await selected.text();
      if (cancel) return;
      const points = parseCloud(text);
      const { drawCloud } = await import("./drawCloud");
      if (cancel) return;
      const scan = drawCloud(root, points);
      dispose = scan.dispose;
      store({ file: selected, points });
      describe(scan.summary);
    }
    inspect(file).catch((error) => {
      if (cancel) return;
      describe("");
      fail(
        error instanceof Error ? error.message : "Unable to open this scan.",
      );
    });
    return () => {
      cancel = true;
      dispose?.();
    };
  }, [file]);
  return (
    <>
      <button
        onClick={() => {
          onOpen();
          dialog.current?.showModal();
        }}
      >
        Inspect LiDAR
      </button>
      <dialog
        aria-label="LiDAR preview"
        ref={dialog}
        onClose={() => {
          open(undefined);
          store(undefined);
          fail("");
          describe("");
        }}
      >
        <div className="line">
          <strong>LiDAR preview</strong>
          <button onClick={() => dialog.current?.close()}>Close</button>
        </div>
        <p>
          Open a local point_cloud.pcd from lidar_mapper. Add a matching JSON
          sidecar to locate a levelled scan. Files stay on this device.
        </p>
        <input
          type="file"
          accept=".pcd"
          aria-label="Local PCD scan"
          onChange={(e) => {
            const scan = e.currentTarget.files?.[0];
            if (scan) open(scan);
            e.currentTarget.value = "";
          }}
        />
        {scanData && scanData.file === file && (
          <ScanPlacement
            {...scanData}
            {...placement}
            onLocate={(p) => {
              placement.onLocate(p);
              dialog.current?.close();
            }}
          />
        )}
        {error && <p role="alert">{error}</p>}
        <div className="scan" ref={preview} hidden={!file || !!error} />
        <p role="status">{details}</p>
        {file && !error && (
          <small>Drag to orbit · Scroll or pinch to zoom</small>
        )}
      </dialog>
    </>
  );
}
