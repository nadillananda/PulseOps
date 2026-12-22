import { emptyState } from "../components.js";
import { formatValue } from "../dom.js";
import { hasMetrics, metricBoard, pressureTile } from "./common.js";
import { folderCard } from "./folders.js";

export default {
  path: "/system",
  title: "System",
  subtitle: "CPU, memory, disk, load and network of the machine PulseOps runs on.",
  iconName: "server",
  usesRange: true,

  mount(root, { thresholds: t, me }) {
    if (!hasMetrics("cpu.")) {
      root.append(emptyState({
        iconName: "server",
        title: "System metrics are switched off",
        body: "PulseOps was started with --no-collect. Start it without that flag to sample this machine.",
        code: "pulseops run",
      }));
      return {};
    }
    const board = metricBoard({
      tiles: [
        { metric: "cpu.percent", label: "CPU", iconName: "cpu", unit: "%", threshold: t["cpu.percent"] },
        { metric: "mem.percent", label: "Memory", iconName: "memory", unit: "%", threshold: t["mem.percent"],
          note: (_, latest) => latest["mem.available_mb"] ? `${formatValue(latest["mem.available_mb"].value / 1024, "", 1)} GB free` : "" },
        pressureTile(),
        { metric: "swap.percent", label: "Swap", iconName: "memory", unit: "%" },
        { metric: "disk.percent", label: "Disk", iconName: "disk", unit: "%", threshold: t["disk.percent"] },
        { metric: "load.1m", label: "Load (1 min)", iconName: "gauge" },
        { metric: "net.recv_kbps", label: "Network in", iconName: "network", unit: "KB/s" },
        { metric: "net.sent_kbps", label: "Network out", iconName: "network", unit: "KB/s" },
      ],
      charts: [
        { title: "CPU", iconName: "cpu", unit: "%", max: 100, threshold: t["cpu.percent"],
          series: [{ metric: "cpu.percent", label: "CPU" }] },
        { title: "Memory", iconName: "memory", unit: "%", max: 100, threshold: t["mem.percent"],
          series: [{ metric: "mem.percent", label: "Memory" }, { metric: "swap.percent", label: "Swap" },
            { metric: "mem.pressure", label: "Pressure" }] },
        { title: "Disk", iconName: "disk", unit: "%", max: 100, threshold: t["disk.percent"],
          series: [{ metric: "disk.percent", label: "Used" }] },
        { title: "Load average", iconName: "gauge", series: [{ metric: "load.1m", label: "1 min" }] },
        { title: "Network", iconName: "network", unit: " KB/s",
          series: [{ metric: "net.recv_kbps", label: "In" }, { metric: "net.sent_kbps", label: "Out" }] },
      ],
    });
    const folders = folderCard(me);
    root.append(board.tilesEl, board.chartsEl, folders.el);
    board.update();
    return { update: board.update, reload: board.load, destroy: folders.destroy };
  },
};
