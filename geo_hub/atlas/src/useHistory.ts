import { useState, useRef, useEffect } from "react";
import { request, type Point, type Page } from "./history";

// A new location invalidates readings but keeps the number of pages the
// grower opened. Never display a previous pin's values during a request.
export function useHistory(
  field: string,
  kind: string,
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
  const [result, setResult] = useState<{
    key: string;
    kind: string;
    page: Page;
  }>();
  const last = useRef<typeof result>(undefined);
  const args = new URLSearchParams({ kind });
  if (source) args.set("source", source);
  if (start) args.set("start", start);
  if (end) args.set("end", end);
  if (point) {
    args.set("latitude", String(point[1]));
    args.set("longitude", String(point[0]));
  }
  const url =
    "/api/portal/fields/" + encodeURIComponent(field) + "/observations?" + args;
  const body = zone ? JSON.stringify({ ring: [...zone, zone[0]] }) : undefined;
  const key = url + (body ?? "");
  useEffect(() => {
    const ctrl = new AbortController();
    loading(true);
    fail("");
    async function load() {
      let page = last.current?.key === key ? last.current.page : undefined;
      const boundary = last.current?.page.boundary;
      // Load more extends the current response. Moving a pin resamples the
      // same span of history sequentially under one cancellation signal.
      for (let i = page ? pages - 1 : 0; i < pages; i++) {
        const data: Page = await request(
          url + "&offset=" + (page?.observations.length ?? 0),
          ctrl.signal,
          body,
        );
        if (ctrl.signal.aborted) return;
        page = {
          ...data,
          boundary: boundary ?? data.boundary,
          observations: [...(page?.observations ?? []), ...data.observations],
        };
        if (!data.more) break;
      }
      if (page) {
        last.current = { key, kind, page };
        setResult(last.current);
      }
    }
    load()
      .catch((e) => {
        if (!ctrl.signal.aborted) fail(e.message);
      })
      .finally(() => {
        if (!ctrl.signal.aborted) loading(false);
      });
    return () => ctrl.abort();
  }, [key, url, body, kind, pages, retry]);
  return {
    page:
      result?.key === key
        ? result.page
        : result?.kind === kind
          ? {
              ...result.page,
              area_ha: null,
              observations: result.page.observations.map((row) => ({
                ...row,
                status: "unsampled",
                zone: undefined,
                value: null,
              })),
            }
          : undefined,
    boundary: result?.page.boundary,
    busy,
    error,
    loadMore: () => show(pages + 1),
    reset: () => show(1),
    retry: () => refresh(retry + 1),
  };
}
