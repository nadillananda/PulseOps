import { codeBlock } from "../components.js";
import { formatValue, h } from "../dom.js";
import { icon } from "../icons.js";
import { live } from "../live.js";
import { hasMetrics, metricBoard } from "./common.js";

export default {
  path: "/database",
  title: "Database",
  subtitle: "Connection usage of your PostgreSQL or MySQL server.",
  iconName: "database",
  usesRange: true,

  mount(root, { thresholds: t }) {
    if (!hasMetrics("db.")) {
      const steps = h("div", { class: "empty" },
        h("div", { class: "ring" }, icon("database", { size: 24 })),
        h("h3", { text: "Database monitoring isn't set up" }),
        h("p", { text: "Add a read-only connection URL to the .env file next to PulseOps (it is never committed), install the driver and restart." }));
      steps.append(
        codeBlock("PULSEOPS_DB_URL=postgresql://pulseops_monitor:<password>@localhost:5432/app"),
        codeBlock("pip install 'pulseops[postgres]'   # or 'pulseops[mysql]'"));
      root.append(steps);
      return {};
    }
    const banner = h("div", { class: "alert", role: "alert", hidden: true },
      icon("alert"), h("span", { text: "PulseOps can't reach the database. The last known values are shown below." }));
    const board = metricBoard({
      tiles: [
        { metric: "db.unreachable", label: "Status", iconName: "database", threshold: 1, spark: false,
          format: (v) => (v >= 1 ? "Down" : "Up"), note: (v) => (v >= 1 ? "Not responding" : "Accepting connections") },
        { metric: "db.connections", label: "Connections", iconName: "users", digits: 0,
          note: (_, latest) => latest["db.max_connections"] ? `of ${formatValue(latest["db.max_connections"].value, "", 0)} allowed` : "" },
        { metric: "db.connections_percent", label: "Usage", iconName: "gauge", unit: "%", threshold: t["db.connections_percent"] },
        { metric: "db.connections_active", label: "Running queries", iconName: "activity", digits: 0 },
        { metric: "db.connections_idle_in_tx", label: "Idle in transaction", iconName: "clock", digits: 0,
          note: () => "Held open without work" },
        { metric: "db.connections_waiting", label: "Waiting on locks", iconName: "lock", digits: 0 },
      ],
      charts: [
        { title: "Connection usage", iconName: "gauge", unit: "%", max: 100, threshold: t["db.connections_percent"], tall: true,
          series: [{ metric: "db.connections_percent", label: "In use" }] },
        { title: "Connection states", iconName: "users", tall: true, series: [
          { metric: "db.connections", label: "Total" },
          { metric: "db.connections_active", label: "Running" },
          { metric: "db.connections_idle_in_tx", label: "Idle in tx" },
          { metric: "db.connections_waiting", label: "Waiting" },
        ] },
      ],
    });
    root.append(banner, board.tilesEl, board.chartsEl);
    const update = () => {
      banner.hidden = !(live.latest["db.unreachable"]?.value >= 1);
      board.update();
    };
    update();
    return { update, reload: board.load };
  },
};
