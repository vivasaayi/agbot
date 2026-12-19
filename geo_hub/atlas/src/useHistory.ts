import { useState, useRef, useEffect, useMemo } from "react";
import { request, type Point, type Page } from "./history";
import { loadObservations } from "../../web/gis/client.mjs";
import type { LayerKind, ObservationHistory } from "../../web/gis/observations";

// Preserve the number of pages opened, never a previous pin's values.
export function useHistory(
  field: string,
  kind: LayerKind,
  source: string,
  start: string,
  end: string,
  point?: Point,
  zone?: Point[],
) {
  const [pages, show] = useState(1);
  const [retry, refresh] = useState(0);
  const [busy, loading] = useState(true);
  const [error, fail] = useState("");
  const [result, setResult] = useState<ObservationHistory>();
  const last = useRef<ObservationHistory>(undefined);
  const query = useMemo(
    () => ({ field, kind, source, start, end, point, zone }),
    [field, kind, source, start, end, point, zone],
  );
  useEffect(() => {
    const ctrl = new AbortController();
    loading(true);
    fail("");
    loadObservations(
      query,
      pages,
      (path, body) => request<Page>(path, ctrl.signal, body),
      last.current,
    )
      .then((history) => {
        if (ctrl.signal.aborted) return;
        last.current = history;
        setResult(history);
      })
      .catch((e) => {
        if (!ctrl.signal.aborted) fail(e.message);
      })
      .finally(() => {
        if (!ctrl.signal.aborted) loading(false);
      });
    return () => ctrl.abort();
  }, [query, pages, retry]);

  const previous = result?.page.field_id === field ? result.page : undefined;
  return {
    page:
      result?.key === JSON.stringify(query)
        ? result.page
        : previous?.kind === kind
          ? {
              ...previous,
              fusion: undefined,
              screening: undefined,
              area_ha: null,
              observations: previous.observations.map((row) => ({
                ...row,
                status: "unsampled",
                zone: undefined,
                value: null,
              })),
            }
          : undefined,
    boundary: previous?.boundary,
    busy,
    error,
    loadMore: () => show(pages + 1),
    loadBatch: () => show(pages + 5),
    reset: () => show(1),
    retry: () => refresh(retry + 1),
  };
}
