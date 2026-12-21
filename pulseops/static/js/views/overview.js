import { card } from "../components.js";
import { duration, h } from "../dom.js";
import { icon } from "../icons.js";
import { live } from "../live.js";
import { incidentItem, metricBoard, pressureTile, remainingEta, topCause } from "./common.js";

export default {
  path: "/overview",
  title: "Overview",
  subtitle: "Health of this machine, your API and your database at a glance.",
  iconName: "layout",
  usesRange: true,

  mount(root, { thresholds: t }) {
    const board = metricBoard({
      tiles: [
        { metric: "cpu.percent", label: "CPU", iconName: "cpu", unit: "%", threshold: t["cpu.percent"] },
        { metric: "mem.percent", label: "Memory", iconName: "memory", unit: "%", threshold: t["mem.percent"] },
        pressureTile(),
        { metric: "disk.percent", label: "Disk", iconName: "disk", unit: "%", threshold: t["disk.percent"] },
        { metric: "api.latency_p95_ms", label: "API p95", iconName: "zap", unit: "ms", threshold: t["api.latency_p95_ms"] },
        { metric: "api.requests_per_s", label: "Requests", iconName: "trend", unit: "/s" },
        { metric: "api.error_percent", label: "API errors", iconName: "alert", unit: "%", threshold: t["api.error_percent"] },
        { metric: "db.connections_percent", label: "DB connections", iconName: "database", unit: "%",
          threshold: t["db.connections_percent"] },
      ],
      charts: [
        { title: "CPU", iconName: "cpu", unit: "%", max: 100, threshold: t["cpu.percent"],
          series: [{ metric: "cpu.percent", label: "CPU" }] },
        { title: "Memory", iconName: "memory", unit: "%", max: 100, threshold: t["mem.percent"],
          series: [{ metric: "mem.percent", label: "Used" }] },
        { title: "API latency", iconName: "zap", unit: "ms", threshold: t["api.latency_p95_ms"],
          series: [{ metric: "api.latency_p95_ms", label: "p95" }, { metric: "api.latency_p50_ms", label: "p50" }] },
        { title: "Database connections", iconName: "database", unit: "%", max: 100, threshold: t["db.connections_percent"],
          series: [{ metric: "db.connections_percent", label: "In use" }] },
      ],
    });

    const hero = h("section", { class: "card hero", "aria-live": "polite" });
    const list = h("div", { class: "incident-list" });
    const viewAll = h("a", { href: "#/incidents", text: "View all" });
    const side = card({ title: "Active incidents", iconName: "alert", meta: viewAll, body: list, className: "side-panel flush" });

    root.append(hero, board.tilesEl, h("div", { class: "overview-grid" }, board.chartsEl, side));

    function renderHero() {
      const open = live.incidents;
      const critical = open.filter((i) => i.severity === "critical");
      const predicted = open.map((i) => [i, remainingEta(i)]).filter(([, eta]) => eta).sort((a, b) => a[1] - b[1]);
      const level = critical.length ? "critical" : open.length ? "warning" : "ok";
      let headline = "All systems normal";
      let detail = `Watching ${Object.keys(live.latest).length} metrics. Predictions look ahead up to 24 hours.`;
      if (open.length) {
        headline = `${open.length} active incident${open.length > 1 ? "s" : ""}`;
        const [first, eta] = predicted[0] || [critical[0] || open[0], null];
        const cause = topCause(first);
        const mostly = cause && !cause.unclear ? ` — mostly ${cause.app}` : "";
        detail = eta ? `Next predicted problem: ${first.title} in ~${duration(eta)}${mostly}.`
          : `${first.message}${mostly ? ` Mostly ${cause.app}.` : ""}`;
      }
      hero.className = `card hero ${level}`;
      hero.replaceChildren(
        h("div", { class: "state" }, icon(level === "ok" ? "checkCircle" : "alert", { size: 24 })),
        h("div", {}, h("h2", { text: headline }), h("p", { class: "muted", text: detail })),
        h("div", { class: "stats" },
          stat(open.length, "Open"), stat(critical.length, "Critical"), stat(predicted.length, "Predicted")));
    }

    function renderIncidents() {
      const open = live.incidents.slice(0, 8);
      list.replaceChildren(...(open.length
        ? open.map((i) => incidentItem(i))
        : [h("div", { class: "empty" }, h("div", { class: "ring" }, icon("checkCircle", { size: 22 })),
            h("h3", { text: "Nothing needs attention" }),
            h("p", { text: "Incidents and predicted problems will show up here." }))]));
    }

    const update = () => {
      board.update();
      renderHero();
      renderIncidents();
    };
    update();
    return { update, reload: board.load };
  },
};

function stat(value, label) {
  return h("div", { class: "stat" }, h("b", { text: String(value) }), h("span", { text: label }));
}
