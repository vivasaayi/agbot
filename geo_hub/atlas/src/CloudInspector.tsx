import { useEffect, useRef, useState } from "react";
import { maxBytes, parseCloud } from "./cloud";

export function CloudInspector({ onOpen }: { onOpen: () => void }) {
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
          fail("");
          describe("");
        }}
      >
        <div className="line">
          <strong>LiDAR preview</strong>
          <button onClick={() => dialog.current?.close()}>Close</button>
        </div>
        <p>
          Open a local point_cloud.pcd from lidar_mapper. Sensor coordinates are
          independent of the field map. Files stay on this device.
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
