import { MapboxOverlay } from "@deck.gl/mapbox";
import { PolygonLayer } from "@deck.gl/layers";
import type { Map } from "maplibre-gl";
import type { Saved } from "./history";

export function showZones(map: Map, zones: Saved[]) {
  const overlay = new MapboxOverlay({
    interleaved: true,
    layers: [
      new PolygonLayer<Saved>({
        id: "saved-zones",
        data: zones,
        getPolygon: (z) => z.ring,
        getLineColor: [124, 226, 255, 240],
        getFillColor: [19, 152, 215, 52],
        lineWidthUnits: "pixels",
        getLineWidth: 2,
        pickable: false,
        stroked: true,
      }),
    ],
  });
  map.addControl(overlay);
  return () => {
    if (map.hasControl(overlay)) map.removeControl(overlay);
  };
}
