import { useEffect, useState } from "react";
import { request, type Saved } from "./history";
import { ZoneRisk } from "./ZoneRisk";
import { ZoneTools, type DrawingProps } from "./Zone";

export function SavedZones({
  fieldId,
  onZones,
  ...tools
}: DrawingProps & { fieldId: string; onZones: (zones: Saved[]) => void }) {
  const path = "/api/portal/fields/" + encodeURIComponent(fieldId) + "/zones";
  const [zones, list] = useState<Saved[]>([]);
  useEffect(() => onZones(zones), [zones, onZones]);
  const [selected, select] = useState<Saved>();
  const [name, rename] = useState("");
  const [saving, setSaving] = useState(false);
  const [message, report] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadError, fail] = useState("");
  const [attempt, retry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    fail("");
    request<Saved[]>(path, controller.signal)
      .then((rows) => {
        if (!controller.signal.aborted) list(rows);
      })
      .catch((e) => {
        if (!controller.signal.aborted) fail(e.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [path, attempt]);
  const { zone, draft, apply } = tools;
  const ring = zone && [...zone, zone[0]];
  const dirty =
    selected &&
    (name.trim() !== selected.name ||
      JSON.stringify(ring) !== JSON.stringify(selected.ring));

  function choose(saved?: Saved) {
    select(saved);
    rename(saved?.name ?? "");
    report("");
    apply(saved?.ring.slice(0, -1));
  }

  async function save(archived: boolean) {
    if (!ring || saving) return;
    setSaving(true);
    report("");
    try {
      const saved = await request<Saved>(
        selected ? path + "/" + selected.zone_id : path,
        AbortSignal.timeout(15000),
        JSON.stringify({
          name: name.trim(),
          ring,
          version: selected?.version,
          archived,
        }),
        selected ? "PUT" : "POST",
      );
      list((previous) =>
        [saved, ...previous.filter((z) => z.zone_id !== saved.zone_id)].sort(
          (a, b) => a.name.localeCompare(b.name),
        ),
      );
      select(saved);
      rename(saved.name);
      report(
        archived
          ? "Zone archived."
          : selected?.archived
            ? "Zone restored."
            : selected
              ? "Zone updated."
              : "Zone saved.",
      );
    } catch (e) {
      report(e instanceof Error ? e.message : "Unable to save zone.");
    } finally {
      setSaving(false);
    }
  }
  if (draft)
    return (
      <ZoneTools
        {...tools}
        apply={(points) => {
          report("");
          apply(points);
        }}
      />
    );
  return (
    <fieldset className="zone-controls" disabled={saving}>
      <ZoneTools
        {...tools}
        archived={selected?.archived}
        apply={() => {
          if (!dirty || window.confirm("Discard unsaved zone changes?"))
            choose();
        }}
      />
      {loadError && (
        <div role="alert">
          {loadError}{" "}
          <button onClick={() => retry(attempt + 1)}>Retry zones</button>
        </div>
      )}
      {zones.length > 0 && (
        <select
          aria-label="Saved zones"
          value={selected?.zone_id ?? ""}
          onChange={(e) => {
            const next = zones.find((z) => z.zone_id === e.target.value);
            if (
              (dirty || (zone && !selected)) &&
              !window.confirm("Discard unsaved zone changes?")
            )
              return;
            choose(next);
          }}
        >
          <option value="" disabled>
            Saved zones ({zones.length})
          </option>
          {[false, true].map((archived) => {
            const group = zones.filter((z) => z.archived === archived);
            return group.length ? (
              <optgroup
                key={String(archived)}
                label={archived ? "Archived" : "Active"}
              >
                {group.map((z) => (
                  <option key={z.zone_id} value={z.zone_id}>
                    {z.name}
                  </option>
                ))}
              </optgroup>
            ) : null;
          })}
        </select>
      )}
      {!dirty && !zone && (
        <ZoneRisk fieldId={fieldId} zones={zones} onInspect={choose} />
      )}
      {zone && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (!selected?.archived && (!selected || dirty)) void save(false);
          }}
        >
          <input
            aria-label="Zone name"
            placeholder="Zone name"
            maxLength={80}
            required
            value={name}
            readOnly={selected?.archived}
            onChange={(e) => {
              rename(e.target.value);
              report("");
            }}
          />
          {!selected?.archived && (
            <button
              className="analyze"
              disabled={loading || !name.trim() || (!!selected && !dirty)}
            >
              {selected ? "Update zone" : "Save zone"}
            </button>
          )}
          {selected && (
            <button
              type="button"
              disabled={loading || dirty}
              onClick={() => save(!selected.archived)}
            >
              {selected.archived ? "Restore zone" : "Archive zone"}
            </button>
          )}
        </form>
      )}
      {(saving || message || dirty) && (
        <small role="status">
          {saving ? "Saving…" : message || "Unsaved changes"}
        </small>
      )}
    </fieldset>
  );
}
