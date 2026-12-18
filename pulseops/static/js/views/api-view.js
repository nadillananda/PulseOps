import { card, dataTable, emptyState, searchBox } from "../components.js";
import { formatValue, h } from "../dom.js";
import { live } from "../live.js";
import { hasMetrics, metricBoard } from "./common.js";

const ROUTE_PREFIX = "api.route_p95_ms:";

export default {
  path: "/api",
  title: "API",
  subtitle: "Latency, throughput and errors read from your access log.",
  iconName: "zap",
  usesRange: true,

  mount(root, { thresholds: t, params, setParams }) {
    if (!hasMetrics("api.")) {
      root.append(emptyState({
        iconName: "zap",
        title: "No API traffic yet",
        body: "Point PulseOps at your API's access log. JSON, logfmt and nginx/Apache lines are detected automatically.",
        code: "pulseops run --access-log /path/to/access.log",
      }));
      return {};
    }
    const slo = t["api.latency_p95_ms"];
    const board = metricBoard({
      tiles: [
        { metric: "api.latency_p50_ms", label: "Latency p50", iconName: "zap", unit: "ms" },
        { metric: "api.latency_p95_ms", label: "Latency p95", iconName: "zap", unit: "ms", threshold: slo },
        { metric: "api.latency_p99_ms", label: "Latency p99", iconName: "zap", unit: "ms" },
        { metric: "api.requests_per_s", label: "Requests", iconName: "trend", unit: "/s" },
        { metric: "api.error_percent", label: "Errors (5xx)", iconName: "alert", unit: "%", threshold: t["api.error_percent"] },
      ],
      charts: [
        { title: "Latency", iconName: "zap", unit: "ms", threshold: slo, tall: true, wide: true, series: [
          { metric: "api.latency_p95_ms", label: "p95" },
          { metric: "api.latency_p50_ms", label: "p50" },
          { metric: "api.latency_p99_ms", label: "p99" },
        ] },
        { title: "Throughput", iconName: "trend", unit: "/s", series: [{ metric: "api.requests_per_s", label: "Requests" }] },
        { title: "Error rate", iconName: "alert", unit: "%", threshold: t["api.error_percent"],
          series: [{ metric: "api.error_percent", label: "5xx" }] },
      ],
    });

    let query = params.get("q") || "";
    const table = dataTable({
      sortKey: "p95",
      columns: [
        { key: "method", label: "Method", sortable: true, render: (r) => h("span", { class: "tag mono", text: r.method }) },
        { key: "path", label: "Route", sortable: true, render: (r) => h("span", { class: "mono", text: r.path }) },
        { key: "p95", label: "p95", sortable: true, align: "right", render: (r) => `${formatValue(r.p95, "ms")} ms` },
        { key: "share", label: "", render: (r) => latencyBar(r.p95, r.max, slo) },
      ],
      empty: "No routes match your search.",
    });
    const search = searchBox({ placeholder: "Filter routes", value: query, onInput: (q) => {
      query = q;
      setParams({ q });
      renderRoutes();
    } });
    const routesCard = card({
      title: "Busiest routes", iconName: "zap", meta: "p95 over the last 30 seconds",
      body: h("div", { class: "toolbar" }, search.el),
    });
    routesCard.append(table.el);

    function renderRoutes() {
      const rows = Object.entries(live.latest)
        .filter(([name]) => name.startsWith(ROUTE_PREFIX))
        .map(([name, { value }]) => {
          const route = name.slice(ROUTE_PREFIX.length);
          const space = route.indexOf(" ");
          return space > 0 ? { method: route.slice(0, space), path: route.slice(space + 1), p95: value }
            : { method: "–", path: route, p95: value };
        });
      const max = Math.max(1, ...rows.map((r) => r.p95));
      const q = query.toLowerCase();
      table.setRows(rows.filter((r) => `${r.method} ${r.path}`.toLowerCase().includes(q)).map((r) => ({ ...r, max })));
    }

    root.append(board.tilesEl, board.chartsEl, routesCard);
    const update = () => {
      board.update();
      renderRoutes();
    };
    update();
    return { update, reload: board.load };
  },
};

function latencyBar(value, max, limit) {
  const level = limit && value >= limit ? "critical" : limit && value >= limit * 0.7 ? "warning" : "";
  const fill = h("i");
  fill.style.width = `${Math.max(2, (value / max) * 100)}%`;
  return h("div", { class: `bar ${level}`, "aria-hidden": "true" }, fill);
}
