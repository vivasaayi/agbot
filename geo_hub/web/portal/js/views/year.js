import {
  fieldActivities,
  fieldTimeseries,
  fieldTimeseriesSummary,
} from "../api.js";
import { fieldYear, firstMonth, reviewOrder } from "../dashboard.js";
import { monthOffset } from "../season.js";

const size = 4;
function el(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function yearCard(card, data) {
  const article = document.createElement("article");
  const link = el("a", "Open field →");
  link.href = "#/field/" + encodeURIComponent(card.field_id);
  article.append(el("h4", card.name), link);
  const work =
    data.total === null
      ? "Activity log unavailable"
      : data.total +
        (data.total === 1 ? " activity logged" : " activities logged");
  article.append(
    el(
      "p",
      [
        work,
        (card.recent_alerts_7d ?? 0) + " alerts in 7 days",
        (card.open_recommendations ?? 0) + " open recommendations",
      ].join(" · "),
    ),
  );
  if (data.signal) {
    article.append(
      el("strong", data.signal.title),
      el("p", data.signal.advice),
    );
    if (data.signal.evidence) article.append(el("p", data.signal.evidence));
  } else article.append(el("p", "No current vegetation assessment."));
  if (data.partial)
    article.append(
      el("p", "Monthly activity types show only the newest 100 records."),
    );
  const table = document.createElement("table");
  table.innerHTML =
    '<thead><tr><th scope="col">Month</th><th scope="col">NDVI</th><th scope="col">Prior year</th><th scope="col">Field work</th></tr></thead>';
  table.createCaption().textContent =
    data.source ?? "Imagery history unavailable";
  const body = table.createTBody();
  for (const month of data.months.slice().reverse()) {
    const row = body.insertRow();
    const label = el("th", month.month);
    label.scope = "row";
    row.append(label);
    for (const value of [month.mean, month.previous]) {
      const cell = row.insertCell();
      cell.textContent = value === null ? "—" : value.toFixed(2);
      if (value !== null) cell.className = "year-observed";
    }
    row.insertCell().textContent =
      month.events === null
        ? "—"
        : [...new Set(month.events)].join(", ") || "None";
  }
  article.append(table);
  return article;
}

export function setupYear(section, cards) {
  const sorted = reviewOrder(cards);
  const root = section.querySelector("#field-year");
  root.hidden = false;
  root.innerHTML = `
 <h3>Year in review</h3>
 <p>All fields, ordered by recent alerts and open recommendations.</p>
 <button id="year-load" type="button" class="primary-button">Review last 12 months</button>
 <p role="status"></p>
 <p hidden id="year-key">NDVI is the monthly mean of observed days. The current UTC month is incomplete. Dashes indicate missing data. Compare the same crop stage before acting.</p>
 <div id="year-results"></div>
 <div class="year-nav" hidden>
   <button type="button">Previous fields</button>
   <button type="button">Next fields</button>
 </div>`;
  const button = root.querySelector("#year-load");
  const status = root.querySelector("[role=status]");
  const results = root.querySelector("#year-results");
  const nav = root.querySelector(".year-nav");
  const [prev, next] = nav.querySelectorAll("button");
  let offset = 0;
  async function load(start) {
    const now = Date.now();
    const from = firstMonth(now);
    const end = new Date(now).toISOString();
    const group = sorted.slice(start, start + size);
    button.disabled = true;
    prev.disabled = next.disabled = true;
    status.textContent = "Loading field histories…";
    results.replaceChildren();
    try {
      for (const card of group) {
        if (!root.isConnected) return;
        const id = card.field_id;
        const [series, log, summary] = await Promise.allSettled([
          fieldTimeseries(id, { start: monthOffset(from, -12) + "-01", end }),
          fieldActivities(id, { from: from + "-01", to: end, pageSize: 100 }),
          fieldTimeseriesSummary(id),
        ]);
        if (!root.isConnected) return;
        const data = fieldYear(id, series.value, log.value, summary.value, now);
        results.append(yearCard(card, data));
      }
      offset = start;
      status.textContent = `Fields ${offset + 1}–${offset + group.length} of ${cards.length} · ${from} to ${end.slice(0, 7)}`;
      root.querySelector("#year-key").hidden = false;
      nav.hidden = cards.length <= size;
      button.textContent = "Refresh histories";
    } catch {
      status.textContent = "Could not finish the review. Try again.";
    } finally {
      button.disabled = false;
      prev.disabled = offset === 0;
      next.disabled = offset + size >= cards.length;
      if (sorted.length > size && root.isConnected) button.focus();
    }
  }
  button.onclick = () => load(offset);
  prev.onclick = () => load(offset - size);
  next.onclick = () => load(offset + size);
}
