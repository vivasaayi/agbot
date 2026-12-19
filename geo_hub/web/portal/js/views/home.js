// Home view: one card per field with health-at-a-glance badges.

import { setupYear } from "./year.js";
import { fields, notificationsSummary } from "../api.js";

const SEVERITY_ORDER = ["critical", "high", "medium", "low"];

function severityClass(severity) {
  const normalized = (severity || "").trim().toLowerCase();
  return SEVERITY_ORDER.includes(normalized)
    ? `severity-${normalized}`
    : "severity-none";
}

function formatDate(iso) {
  if (!iso) {
    return "No scenes yet";
  }
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleDateString();
}

function fieldCard(card) {
  const item = document.createElement("a");
  item.className = "field-card";
  item.href = `#/field/${encodeURIComponent(card.field_id)}`;

  const cropSeason = [card.crop, card.season].filter(Boolean).join(" · ");
  item.innerHTML = `
    <div class="field-card-top">
      <span class="field-name"></span>
      <span class="field-badges"></span>
    </div>
    <div class="field-card-meta">
      <span class="field-crop"></span>
      <span class="field-scene muted"></span>
    </div>
  `;
  function badge(style, label) {
    const pill = document.createElement("span");
    pill.className = "pill " + style;
    pill.textContent = label;
    item.querySelector(".field-badges").append(pill);
  }
  if (card.latest_finding_severity) {
    badge(severityClass(card.latest_finding_severity), card.latest_finding_severity);
  }
  if (card.open_recommendations > 0) badge("pill-recs", `${card.open_recommendations} to do`);
  if (card.recent_alerts_7d > 0) badge("pill-alerts", `${card.recent_alerts_7d} ${card.recent_alerts_7d === 1 ? "alert" : "alerts"} (7d)`);
  item.querySelector(".field-scene").textContent = card.latest_scene_at
    ? "Latest scene " + formatDate(card.latest_scene_at)
    : "No scenes yet";
  item.querySelector(".field-name").textContent = card.name;
  item.querySelector(".field-crop").textContent = cropSeason || "—";
  return item;
}

export async function renderHome(container) {
  const section = document.createElement("section");
  section.className = "view home-view";
  section.innerHTML = `
    <h2>Your fields</h2>
    <a href="#/add-field" class="primary-button">Add field</a>
    <p id="home-summary" class="muted" hidden></p>
    <section id="field-year" hidden></section>
    <label hidden>Show fields
      <select id="home-filter" disabled>
        <option value="all">All fields</option>
        <option value="alerts">Alerts in the last 7 days</option>
        <option value="tasks">Open recommendations</option>
      </select>
    </label>
    <div id="field-list" class="card-list" aria-live="polite">
      <p class="muted">Loading fields…</p>
    </div>
  `;
  container.appendChild(section);

  const list = section.querySelector("#field-list");
  const summaryLine = section.querySelector("#home-summary");

  // The badge summary is decorative; field cards are the primary content.
  notificationsSummary()
    .then((summary) => {
      const parts = [];
      if (summary.unread_reports > 0) {
        parts.push(`${summary.unread_reports} unread reports`);
      }
      if (summary.open_recommendations > 0) {
        parts.push(`${summary.open_recommendations} open recommendations`);
      }
      if (summary.alerts_last_7d > 0) {
        parts.push(`${summary.alerts_last_7d} alerts this week`);
      }
      if (parts.length > 0) {
        summaryLine.textContent = parts.join(" · ");
        summaryLine.hidden = false;
      }
    })
    .catch(() => {});

  try {
    const cards = await fields();
    list.innerHTML = "";
    if (cards.length === 0) {
      list.innerHTML =
        '<p class="muted">Add your first field to start monitoring. You can draw its boundary on a map or import a GeoJSON file.</p>';
      return;
    }
    setupYear(section, cards);
    const filter = section.querySelector("#home-filter");
    filter.closest("label").hidden = false;
    filter.disabled = false;
    filter.onchange = () => {
      const selected = cards.filter(card => {
        if (filter.value === "alerts") return card.recent_alerts_7d > 0;
        if (filter.value === "tasks") return card.open_recommendations > 0;
        return true;
      });
      list.replaceChildren(...selected.map(fieldCard));
      if (!selected.length) list.textContent = "No fields match this filter.";
    };
    filter.onchange();
  } catch (error) {
    list.innerHTML = "";
    const message = document.createElement("p");
    message.className = "error-text";
    message.textContent = error.offline
      ? "Offline — field data is unavailable until you reconnect."
      : "Could not load your fields. Pull to refresh or try again later.";
    list.appendChild(message);
  }
}
