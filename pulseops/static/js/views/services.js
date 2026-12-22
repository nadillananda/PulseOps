import { api } from "../api.js";
import { drawSparkline } from "../chart.js";
import { badge, card, codeBlock, dataTable } from "../components.js";
import { formatValue, h } from "../dom.js";
import { icon } from "../icons.js";
import { live } from "../live.js";
import { metricBoard } from "./common.js";

const RANGE_LABEL = { 900: "15 min", 3600: "1 h", 21600: "6 h", 86400: "24 h" };

export default {
  path: "/services",
  title: "Services",
  subtitle: "Health checks of your sites and APIs, and Redis.",
  iconName: "globe",
  usesRange: true,

  mount(root, { thresholds: t }) {
    let view = null;
    const ready = api("/api/services").then((config) => {
      view = build(root, config, t);
      return view.reload();
    });
    return {
      update: () => view?.update(),
      reload: () => (view ? view.reload() : ready),
    };
  },
};

function build(root, config, t) {
  if (!config.checks.length && !config.redis) {
    root.append(setupHelp());
    return { update() {}, reload: async () => {} };
  }
  const parts = [];
  let checks = null;
  if (config.checks.length) {
    checks = checkTable(config);
    parts.push(checks.el);
  }
  const redis = metricBoard({
    tiles: [
      { metric: "redis.unreachable", label: "Redis", iconName: "database", threshold: 1, spark: false,
        format: (v) => (v >= 1 ? "Down" : "Up"), note: (v) => (v >= 1 ? "Not responding" : "Answering") },
      { metric: "redis.memory_percent", label: "Memory", iconName: "memory", unit: "%", threshold: t["redis.memory_percent"],
        note: (_, latest) => (latest["redis.used_memory_mb"] && latest["redis.maxmemory_mb"]
          ? `${formatValue(latest["redis.used_memory_mb"].value, "", 0)} of ${formatValue(latest["redis.maxmemory_mb"].value, "", 0)} MB`
          : "") },
      { metric: "redis.connected_clients", label: "Clients", iconName: "users", digits: 0,
        note: (_, latest) => (latest["redis.maxclients"] ? `of ${formatValue(latest["redis.maxclients"].value, "", 0)} allowed` : "") },
      { metric: "redis.ops_per_sec", label: "Commands", iconName: "trend", unit: "/s", digits: 0 },
      { metric: "redis.evicted_per_s", label: "Evicted keys", iconName: "trash", unit: "/s",
        note: () => "Dropped to make room" },
    ],
    charts: [
      { title: "Redis memory", iconName: "memory", unit: "%", max: 100, threshold: t["redis.memory_percent"],
        series: [{ metric: "redis.memory_percent", label: "Of maxmemory" }] },
      { title: "Redis traffic", iconName: "trend", unit: "/s",
        series: [{ metric: "redis.ops_per_sec", label: "Commands" }, { metric: "redis.evicted_per_s", label: "Evicted" }] },
    ],
  });
  if (config.redis) parts.push(h("h2", { class: "section-title" }, icon("database", { size: 16 }), "Redis"), redis.tilesEl, redis.chartsEl);
  root.append(...parts);

  return {
    update() {
      checks?.update();
      if (config.redis) redis.update();
    },
    async reload() {
      await Promise.all([checks?.reload(), config.redis ? redis.load() : null]);
      this.update();
    },
  };
}

/** One row per health check: status, response time, HTTP status, uptime over the range, trend. */
function checkTable(config) {
  const metric = (prefix, name) => `http.${prefix}:${name}`;
  const value = (prefix, name) => live.latest[metric(prefix, name)]?.value;
  const uptimeHead = h("span");
  const table = dataTable({
    sortKey: "name",
    sortDir: "asc",
    empty: "No health checks.",
    columns: [
      { key: "state", label: "Status", sortable: true, render: (r) => r.state === "up" ? badge("ok", "Up")
        : r.state === "down" ? badge("critical", "Down") : h("span", { class: "faint", text: "Waiting" }) },
      { key: "name", label: "Check", sortable: true, render: (r) => h("div", { class: "check-cell" },
        h("b", { text: r.name }), h("span", { class: "faint mono", text: r.url })) },
      { key: "latency", label: "Response", sortable: true, align: "right", render: (r) => (r.latency == null ? "–"
        : h("span", { class: r.latency >= config.slow_ms ? "warn-text" : "", text: `${formatValue(r.latency, "ms", 0)} ms` })) },
      { key: "status", label: "HTTP", sortable: true, align: "right", render: (r) => (r.status == null ? "No answer" : String(r.status)) },
      { key: "uptime", label: uptimeHead, sortable: true, align: "right", render: (r) => (r.uptime == null ? "–"
        : `${formatValue(r.uptime, "%", r.uptime >= 99.95 ? 0 : 2)}%`) },
      { key: "trend", label: "Response time", render: (r) => spark(r) },
    ],
  });
  const el = card({ title: "Health checks", iconName: "globe",
    meta: `Every ${formatValue(config.check_interval_s, "", 0)} s · slow above ${formatValue(config.slow_ms, "ms", 0)} ms`,
    body: null, className: "flush" });
  el.querySelector(".card-body").append(table.el);

  function rows() {
    return config.checks.map(({ name, url }) => {
      const up = value("up", name);
      const ups = live.history.get(metric("up", name)) || [];
      return {
        name, url,
        state: up == null ? "waiting" : up >= 1 ? "up" : "down",
        latency: value("latency_ms", name),
        status: value("status", name),
        uptime: ups.length ? (100 * ups.reduce((sum, [, v]) => sum + v, 0)) / ups.length : null,
        history: (live.history.get(metric("latency_ms", name)) || []).slice(-60),
      };
    });
  }

  return {
    el,
    update() {
      uptimeHead.textContent = `Uptime (${RANGE_LABEL[live.range] || "range"})`;
      table.setRows(rows());
    },
    reload: () => live.load(config.checks.flatMap(({ name }) => [metric("up", name), metric("latency_ms", name)])),
  };
}

function spark(row) {
  const canvas = h("canvas", { class: "spark", "aria-hidden": "true" });
  requestAnimationFrame(() => drawSparkline(canvas, row.history, row.state === "down" ? "--crit" : "--accent"));
  return canvas;
}

function setupHelp() {
  const el = h("div", { class: "empty" },
    h("div", { class: "ring" }, icon("globe", { size: 24 })),
    h("h3", { text: "No services to watch yet" }),
    h("p", { text: "List the URLs to check in the .env file next to PulseOps, and add Redis if you use it. Then restart." }));
  el.append(
    codeBlock("PULSEOPS_HTTP_CHECKS=shop=https://shop.example.com/health,api=http://localhost:3000/healthz"),
    codeBlock("PULSEOPS_REDIS_URL=redis://pulseops:<password>@localhost:6379/0   # needs: pip install 'pulseops[redis]'"));
  return el;
}
