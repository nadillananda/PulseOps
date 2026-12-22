// Building blocks shared by several pages.
import { badge, chartCard, statTile } from "../components.js";
import { clockTime, duration, formatMB, formatValue, h, timeAgo } from "../dom.js";
import { live } from "../live.js";

export const SOURCE_LABELS = { system: "System", api: "API", database: "Database", services: "Services", hosts: "Hosts" };

/** macOS memory pressure tile: the kernel's level, as Activity Monitor shows it. Hidden elsewhere. */
export function pressureTile() {
  const LEVELS = { 1: "Normal", 2: "Warning", 4: "Critical" };
  const COLOURS = { 2: "warning", 4: "critical" };
  return {
    metric: "mem.pressure", label: "Memory pressure", iconName: "gauge",
    format: (_, latest) => LEVELS[latest["mem.pressure_level"]?.value] || "–",
    level: (_, latest) => COLOURS[latest["mem.pressure_level"]?.value] || "",
    note: (v) => `${Math.round(100 - v)}% free (macOS)`,
  };
}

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
    causeLine(incident),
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
  el.addEventListener("click", (e) => {
    if (!e.target.closest("a")) toggle(); // links inside the details work as links
  });
  el.addEventListener("keydown", (e) => {
    if (e.target !== el) return;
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
  return h("div", { class: "incident-more" },
    h("dl", { class: "details" }, rows.map(([k, v]) => h("div", {}, h("dt", { text: k }), h("dd", { text: v })))),
    causeList(incident));
}

// Likely causes (which app is behind it). A cause without an app is "System & other".

const CAUSE_DETAIL = {
  memory: (c) => `+${formatMB(c.increase)} in 30 min`,
  cpu: (c) => `${formatValue(c.increase, "%", 1)}% CPU over 5 min`,
  connections: (c) => `+${formatValue(c.increase, "", 0)} connections in 30 min`,
  disk: (c) => `+${formatMB(c.increase)} in 6 h`,
};
const SHARE_OF = { memory: "of the rise", cpu: "of CPU in use", connections: "of the rise", disk: "of the rise" };
const percent = (share) => `${Math.round(share * 100)}%`;

/** The app to name, { unclear: true } when the visible apps explain under half, or null. */
export function topCause(incident) {
  const causes = incident.causes || [];
  const other = causes.find((c) => c.app == null);
  if (other && other.share > 0.5) return { unclear: true, metric: other.metric };
  return causes.find((c) => c.app != null) || null;
}

function causeLine(incident) {
  const top = topCause(incident);
  if (!top) return null;
  if (top.unclear) {
    const what = top.metric === "cpu" ? "the load" : "the rise";
    return h("div", { class: "cause" }, h("span", { class: "faint", text: "Likely cause unclear: " }),
      `most of ${what} is System & other`);
  }
  return h("div", { class: "cause" }, h("span", { class: "faint", text: "Likely cause: " }), h("b", { text: top.app }),
    ` ${CAUSE_DETAIL[top.metric]?.(top) ?? ""} · ${percent(top.share)} ${SHARE_OF[top.metric] ?? ""}`);
}

function causeList(incident) {
  const causes = incident.causes || [];
  if (!causes.length) return null;
  const metric = causes[0].metric;
  const [href, label] = metric === "connections" ? ["#/database", "View database"]
    : metric === "disk" ? ["#/system", "View folders"]
    : [`#/apps?sort=${metric === "cpu" ? "cpu" : "growth"}`, "View all apps"];
  return h("div", { class: "causes" },
    h("div", { class: "causes-head" }, h("h3", { text: "Likely causes" }), h("a", { href, text: label })),
    h("ul", {}, causes.map((c) => h("li", {},
      h("span", { class: c.app == null ? "name faint" : "name", text: c.app ?? "System & other" }),
      h("span", { class: "faint num", text: CAUSE_DETAIL[c.metric]?.(c) ?? "" }),
      shareBar(c.share),
      h("span", { class: "num share", text: percent(c.share) })))));
}

export function shareBar(fraction, level = "") {
  const fill = h("i");
  fill.style.width = `${Math.max(2, Math.min(1, fraction) * 100)}%`;
  return h("div", { class: `bar ${level}`.trim(), "aria-hidden": "true" }, fill);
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
