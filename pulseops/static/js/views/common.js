// Building blocks shared by several pages.
import { badge, chartCard, statTile } from "../components.js";
import { clockTime, duration, formatValue, h, timeAgo } from "../dom.js";
import { live } from "../live.js";

export const SOURCE_LABELS = { system: "System", api: "API", database: "Database" };

/** Seconds until a predicted incident hits its limit, counted from now. */
export function remainingEta(incident) {
  if (incident.resolved_ts || !incident.eta_seconds) return null;
  return Math.max(0, incident.eta_seconds - (Date.now() / 1000 - incident.updated_ts));
}

export function incidentItem(incident, { expandable = false } = {}) {
  const state = incident.resolved_ts ? "resolved" : incident.severity;
  const eta = remainingEta(incident);
  const when = incident.resolved_ts ? `Resolved ${timeAgo(incident.resolved_ts)}` : `Opened ${timeAgo(incident.created_ts)}`;
  const el = h("article", { class: expandable ? "incident expandable" : "incident" },
    badge(state),
    h("div", { class: "title", text: incident.title }),
    h("div", { class: "when", text: when }),
    h("div", { class: "msg", text: withoutTitle(incident) }),
    h("div", { class: "tags" },
      h("span", { class: "tag", text: SOURCE_LABELS[incident.source] || incident.source }),
      eta != null && h("span", { class: "tag eta", text: `Predicted in ~${duration(eta)}` }),
      h("span", { class: "tag", text: `#${incident.id}` })));
  if (!expandable) return el;

  el.tabIndex = 0;
  el.setAttribute("role", "button");
  el.setAttribute("aria-expanded", "false");
  let details = null;
  const toggle = () => {
    if (details) {
      details.remove();
      details = null;
    } else {
      details = incidentDetails(incident);
      el.append(details);
    }
    el.setAttribute("aria-expanded", String(Boolean(details)));
  };
  el.addEventListener("click", toggle);
  el.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      toggle();
    }
  });
  return el;
}

// Messages start with the rule title, which the card already shows as its heading.
function withoutTitle({ title, message }) {
  return message.startsWith(`${title}: `) ? message.slice(title.length + 2) : message;
}

function incidentDetails(incident) {
  const end = incident.resolved_ts || Date.now() / 1000;
  const rows = [
    ["Opened", clockTime(incident.created_ts, true)],
    ["Last checked", clockTime(incident.updated_ts, true)],
    ["Resolved", incident.resolved_ts ? clockTime(incident.resolved_ts, true) : "Still open"],
    ["Duration", duration(end - incident.created_ts)],
    ["Value", incident.value == null ? "–" : formatValue(incident.value)],
    ["Rule", incident.kind],
  ];
  return h("dl", { class: "details" }, rows.map(([k, v]) => h("div", {}, h("dt", { text: k }), h("dd", { text: v }))));
}

/**
 * Tiles + charts that follow the live stream and the selected time range.
 * Tiles and charts stay hidden until their metric has data.
 */
export function metricBoard({ tiles = [], charts = [] }) {
  const tileItems = tiles.map(statTile);
  const chartItems = charts.map(chartCard);
  const tilesEl = h("div", { class: "tiles" }, tileItems.map((t) => t.el));
  const chartsEl = h("div", { class: "charts" }, chartItems.map((c) => c.el));
  const metrics = [...tiles.map((t) => t.metric), ...chartItems.flatMap((c) => c.chart.metrics)];

  function update() {
    for (const tile of tileItems) tile.update(live.latest, live.history.get(tile.metric));
    for (const { el, chart } of chartItems) {
      el.hidden = !chart.metrics.some((m) => m in live.latest);
      chart.range = live.range;
      chart.setData(Object.fromEntries(chart.metrics.map((m) => [m, live.history.get(m) || []])));
    }
  }

  async function load() {
    await live.load(metrics);
    update();
  }

  return { tilesEl, chartsEl, load, update };
}

export function hasMetrics(prefix) {
  return Object.keys(live.latest).some((name) => name.startsWith(prefix));
}
