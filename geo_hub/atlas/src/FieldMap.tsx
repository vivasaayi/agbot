import {
  catalogTileTemplate,
  apiAuthorization,
} from "../../web/gis/client.mjs";
import { useEffect, useRef, useState } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { geometry, portalToken, type Point, type Saved } from "./history";

type Props = {
  boundary: unknown;
  product?: string;
  swipe?: string;
  change?: string;
  follow?: maplibregl.Map;
  opacity: number;
  showBoundary: boolean;
  zones?: Saved[];
  onFrame: (state: "loading" | "failed" | "ready") => void;
  point?: Point;
  outline?: Point[];
  onPick: (point: Point) => void;
};
export function FieldMap({
  boundary,
  product,
  swipe,
  change,
  follow,
  point,
  outline,
  opacity,
  showBoundary,
  zones,
  onFrame,
  onPick,
}: Props) {
  const [overlayError, setOverlayError] = useState(false);
  const [referenceFrame, setReferenceFrame] = useState<
    "loading" | "failed" | "ready"
  >("loading");
  const [split, move] = useState(50);
  const container = useRef<HTMLDivElement>(null);
  const [map, setMap] = useState<maplibregl.Map>();
  const [problem, setProblem] = useState("");
  const boundsRef = useRef<[number, number, number, number]>(undefined);
  const [painted, setPainted] = useState<string>();
  useEffect(() => {
    onFrame(
      problem
        ? "failed"
        : !product || painted !== (change ?? product)
          ? "loading"
          : swipe
            ? referenceFrame
            : "ready",
    );
  }, [problem, product, painted, change, swipe, referenceFrame, onFrame]);
  const pickRef = useRef(onPick);
  useEffect(() => {
    pickRef.current = onPick;
  }, [onPick]);
  const fit = useRef(() => {});
  useEffect(() => {
    let m: maplibregl.Map;
    try {
      m = new maplibregl.Map({
        container: container.current!,
        style: { version: 8, sources: {}, layers: [] },
        interactive: !follow,
        renderWorldCopies: false,
        attributionControl: false,
        dragRotate: false,
        touchPitch: false,
        transformRequest(url) {
          const authorization = apiAuthorization(
            url,
            location.origin,
            portalToken(),
          );
          if (authorization)
            return {
              url,
              headers: { Authorization: authorization },
              credentials: "same-origin",
            };
          return { url };
        },
      });
    } catch {
      setProblem("Map unavailable. Enable WebGL to view imagery.");
      return;
    }
    if (!follow)
      m.addControl(new maplibregl.NavigationControl({ showCompass: false }));
    if (!follow) m.addControl(new maplibregl.ScaleControl({ unit: "metric" }));
    m.on("load", () => setMap(m));
    m.on("error", () =>
      setProblem("Map layer unavailable. Check your connection or session."),
    );
    m.on("click", (e) => {
      if (
        m.getLayer("area") &&
        m.queryRenderedFeatures(e.point, { layers: ["area"] }).length
      )
        pickRef.current([e.lngLat.lng, e.lngLat.lat]);
    });
    const observer = new ResizeObserver(() => m.resize());
    observer.observe(container.current!);
    return () => {
      observer.disconnect();
      m.remove();
    };
  }, [follow]);
  useEffect(() => {
    if (!map || boundary === undefined) return;
    const shape = geometry(boundary);
    if (!shape) {
      setProblem("No field boundary to display.");
      return;
    }
    const bounds = new maplibregl.LngLatBounds();
    const polys =
      shape.type === "Polygon" ? [shape.coordinates] : shape.coordinates;
    for (const polygon of polys)
      for (const p of polygon[0]) bounds.extend([p[0], p[1]]);
    boundsRef.current = [
      bounds.getWest(),
      bounds.getSouth(),
      bounds.getEast(),
      bounds.getNorth(),
    ];
    fit.current = () =>
      map.fitBounds(bounds, { padding: 54, maxZoom: 19, duration: 0 });
    fit.current();
    map.addSource("boundary", {
      type: "geojson",
      data: { type: "Feature", geometry: shape, properties: {} },
    });
    map.addLayer({
      id: "area",
      type: "fill",
      source: "boundary",
      paint: { "fill-color": "#53bf99", "fill-opacity": 0.08 },
    });
    map.addLayer({
      id: "outline",
      type: "line",
      source: "boundary",
      paint: { "line-color": "#ddfb98", "line-width": 2 },
    });
    return () => {
      if (!map.getStyle()) return;
      map.removeLayer("outline");
      map.removeLayer("area");
      map.removeSource("boundary");
    };
  }, [map, boundary]);
  useEffect(() => {
    if (!map?.getLayer("area")) return;
    // Keep an invisible fill active for point hit testing.
    map.setPaintProperty("area", "fill-opacity", showBoundary ? 0.08 : 0);
    map.setLayoutProperty(
      "outline",
      "visibility",
      showBoundary ? "visible" : "none",
    );
  }, [map, showBoundary, boundary]);
  useEffect(() => {
    setOverlayError(false);
    if (!map || !zones?.length) return;
    let remove: (() => void) | undefined;
    let active = true;
    import("./zoneOverlay")
      .then(({ showZones }) => {
        if (active) remove = showZones(map, zones);
      })
      .catch(() => {
        if (active) setOverlayError(true);
      });
    return () => {
      active = false;
      remove?.();
    };
  }, [zones, map]);
  useEffect(() => {
    if (!follow || !map) return;
    const sync = () => {
      map.jumpTo({
        center: follow.getCenter(),
        zoom: follow.getZoom(),
        bearing: follow.getBearing(),
        pitch: follow.getPitch(),
      });
    };
    sync();
    follow.on("move", sync);
    return () => {
      follow.off("move", sync);
    };
  }, [map, follow, boundary]);
  useEffect(() => {
    if (!map || !product || !boundsRef.current) return;
    setProblem("");
    const url = location.origin + (change ?? catalogTileTemplate(product));
    map.addSource("imagery", {
      type: "raster",
      tiles: [url],
      bounds: boundsRef.current,
      tileSize: 256,
      maxzoom: 20,
    });
    map.addLayer(
      {
        id: "raster",
        type: "raster",
        source: "imagery",
        paint: { "raster-resampling": "nearest", "raster-fade-duration": 0 },
      },
      map.getLayer("area") ? "area" : undefined,
    );
    const ready = () => {
      if (map.isSourceLoaded("imagery")) setPainted(change ?? product);
    };
    map.on("idle", ready);
    return () => {
      map.off("idle", ready);
      setPainted(undefined);
      if (!map.getStyle()) return;
      map.removeLayer("raster");
      map.removeSource("imagery");
    };
  }, [map, product, change, boundary]);
  useEffect(() => {
    if (map?.getLayer("raster"))
      map.setPaintProperty("raster", "raster-opacity", opacity / 100);
  }, [map, product, opacity, change, boundary]);
  useEffect(() => {
    if (!map || !outline?.length) return;
    const closed = outline.length >= 3;
    map.addSource("corners", {
      type: "geojson",
      data: {
        type: "Feature",
        properties: {},
        geometry: { type: "MultiPoint", coordinates: outline },
      },
    });
    if (outline.length >= 2) {
      map.addSource("zone", {
        type: "geojson",
        data: {
          type: "Feature",
          properties: {},
          geometry: closed
            ? { type: "Polygon", coordinates: [[...outline, outline[0]]] }
            : { type: "LineString", coordinates: outline },
        },
      });
      if (closed)
        map.addLayer({
          id: "zone-fill",
          type: "fill",
          source: "zone",
          paint: { "fill-color": "#ffb63c", "fill-opacity": 0.22 },
        });
      map.addLayer({
        id: "zone-edge",
        type: "line",
        source: "zone",
        paint: { "line-color": "#733815", "line-width": 4 },
      });
      map.addLayer({
        id: "zone-line",
        type: "line",
        source: "zone",
        paint: { "line-color": "#ffd678", "line-width": 2 },
      });
    }
    map.addLayer({
      id: "vertices",
      type: "circle",
      source: "corners",
      paint: {
        "circle-color": "#fff2cb",
        "circle-stroke-color": "#713b14",
        "circle-stroke-width": 2,
        "circle-radius": 5,
      },
    });
    return () => {
      if (!map.getStyle()) return;
      for (const id of ["vertices", "zone-line", "zone-edge", "zone-fill"])
        if (map.getLayer(id)) map.removeLayer(id);
      for (const id of ["zone", "corners"])
        if (map.getSource(id)) map.removeSource(id);
    };
  }, [map, outline]);
  useEffect(() => {
    if (!map || !point) return;
    const pin = document.createElement("div");
    pin.className = "pin";
    const marker = new maplibregl.Marker({ element: pin })
      .setLngLat(point)
      .addTo(map);
    return () => {
      marker.remove();
    };
  }, [map, point]);
  return (
    <>
      <div
        ref={container}
        className="map"
        aria-busy={!!product && painted !== (change ?? product) && !problem}
        aria-label="Field map"
      />
      {map && swipe && (
        <>
          <div
            className="swipe-map"
            aria-hidden="true"
            style={{ clipPath: "inset(0 " + (100 - split) + "% 0 0)" }}
          >
            <FieldMap
              boundary={boundary}
              product={swipe}
              follow={map}
              onFrame={setReferenceFrame}
              zones={zones}
              showBoundary={showBoundary}
              opacity={opacity}
              point={point}
              outline={outline}
              onPick={onPick}
            />
          </div>
          <div className="divider" style={{ left: split + "%" }} />
          <input
            className="split"
            type="range"
            aria-label="Comparison divider"
            min={0}
            max={100}
            value={split}
            onChange={(e) => move(+e.target.value)}
          />
        </>
      )}
      {!follow && (
        <button className="fit" onClick={() => fit.current()}>
          ⌖ Fit field
        </button>
      )}
      {(problem || overlayError || (swipe && referenceFrame === "failed")) && (
        <p className="warning" role="alert">
          {problem ||
            (overlayError
              ? "Saved zone overlay unavailable."
              : "Reference map unavailable.")}
        </p>
      )}
    </>
  );
}
