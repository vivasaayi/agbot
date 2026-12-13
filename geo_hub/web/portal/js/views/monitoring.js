import { alerts, fieldTimeseriesSummary } from "../api.js";
import {
  monthOffset,
  reportSources,
  seasonRows,
  seasonCSV,
  fieldAlerts,
  screeningMessage,
} from "../season.js";

function text(tag, content, className = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = content;
  return node;
}

function scoutingDraft(section, evidence) {
  const details = section.querySelector("#fd-add-activity");
  const type = details.querySelector(".af-type");
  const note = details.querySelector(".af-note");
  // Preserve a partially edited activity, including its type and quantities.
  if (
    type.value === "other" &&
    !note.value &&
    ![...details.querySelectorAll(".af-quantity,.af-unit,.af-cost")].some(
      (input) => input.value,
    )
  ) {
    type.value = "scouting";
    note.value = evidence;
  }
  details.open = true;
  note.focus();
  details.scrollIntoView({ block: "center" });
}

export function setupMonitoring(section, fieldId) {
  const panel = section.querySelector("#fd-screening");
  const feed = section.querySelector("#fd-alerts");
  let request = 0;
  return function refresh() {
    const current = ++request;
    panel.textContent = "Checking vegetation trends…";
    feed.textContent = "Loading alerts…";
    fieldTimeseriesSummary(fieldId)
      .then((summary) => {
        if (current !== request) return;
        const message = screeningMessage(summary);
        panel.replaceChildren(
          text("strong", message.title),
          text("p", message.advice),
        );
        if (!message.support) return;
        if (message.evidence)
          panel.append(text("p", message.evidence, "signal-values"));
        panel.append(text("p", message.support, "muted small-note"));
        const scout = text(
          "button",
          "Log scouting visit",
          "small-button secondary",
        );
        scout.type = "button";
        scout.onclick = () =>
          scoutingDraft(
            section,
            [message.title, message.evidence].filter(Boolean).join(" · "),
          );
        panel.append(scout);
      })
      .catch(() => {
        if (current === request)
          panel.textContent =
            "Vegetation check unavailable. Refresh status to retry.";
      });
    alerts()
      .then((data) => {
        if (current !== request) return;
        const recent = fieldAlerts(data, fieldId);
        feed.replaceChildren();
        if (!recent.length) {
          feed.append(
            text(
              "li",
              "No alerts for this field in the latest farm feed.",
              "muted small-note",
            ),
          );
        }
        for (const alert of recent) {
          const item = document.createElement("li");
          item.append(text("strong", alert.event_type.replaceAll("_", " ")));
          const info = [
            alert.severity,
            alert.lifecycle_state,
            new Date(alert.fired_at).toLocaleDateString(),
          ];
          item.append(
            text("div", info.filter(Boolean).join(" · "), "muted small-note"),
          );
          if (alert.explanation) item.append(text("p", alert.explanation));
          feed.append(item);
        }
      })
      .catch(() => {
        if (current === request)
          feed.replaceChildren(
            text(
              "li",
              "Alert feed unavailable. Refresh status to retry.",
              "muted",
            ),
          );
      });
  };
}

export function setupSeason(section, fieldId) {
  const card = section.querySelector("#fd-season");
  const input = card.querySelector("input");
  const table = card.querySelector("table");
  const body = table.querySelector("tbody");
  const summary = card.querySelector("[role=status]");
  const download = card.querySelector("button");
  input.max = new Date().toISOString().slice(0, 7);
  input.value = monthOffset(input.max, -11);
  const source = card.querySelector("select");
  let sources = [];
  let rows;
  function update() {
    const points = sources[source.selectedIndex]?.points;
    const valid =
      points &&
      input.validity.valid &&
      /^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(input.value) &&
      input.value >= input.min &&
      input.value <= input.max;
    table.hidden = !valid;
    download.disabled = true;
    body.replaceChildren();
    if (!valid) {
      summary.textContent = `Choose a start month between ${input.min} and ${input.max}. Use YYYY-MM.`;
      return;
    }
    rows = seasonRows(points, input.value);
    const available = rows.filter((row) => row.days).length;
    summary.textContent = `${rows[0].month} to ${rows[11].month} · ${available} of 12 months with observations`;
    for (const row of rows) {
      const tr = document.createElement("tr");
      const label = text("th", row.month);
      label.scope = "row";
      tr.append(label);
      const days =
        row.status === "upcoming"
          ? "Future"
          : row.status === "partial"
            ? row.days + "*"
            : row.days || "Gap";
      for (const value of [
        days,
        row.mean?.toFixed(3),
        row.previous?.toFixed(3),
      ]) {
        tr.append(text("td", value ?? "—"));
      }
      body.append(tr);
    }
    download.disabled = !available;
  }
  input.addEventListener("input", update);
  source.addEventListener("change", update);
  download.onclick = () => {
    const blob = new Blob(
      [seasonCSV(fieldId, rows, sources[source.selectedIndex].name)],
      {
        type: "text/csv;charset=utf-8",
      },
    );
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `field-ndvi-${rows[0].month}.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  };
  return function display(series, firstDate) {
    card.hidden = !series;
    if (!series) return;
    // Require a full prior-year window after the date filter, including
    // the first of that prior month. All-history removes this restriction.
    input.min = firstDate ? monthOffset(firstDate.slice(0, 7), 13) : "1900-01";
    card.querySelector(".season-history").hidden = !firstDate;
    const previous = source.value;
    sources = reportSources(series);
    source.replaceChildren(...sources.map((s) => new Option(s.name, s.name)));
    if (sources.some((s) => s.name === previous)) source.value = previous;
    source.disabled = sources.length < 2;
    update();
  };
}
