import { api } from "../api.js";
import { LineChart, drawSparkline } from "../chart.js";
import { badge, card, chipGroup, dataTable, downloadButton, emptyState, modal, searchBox, statTile } from "../components.js";
import { formatMB, formatValue, h, timeAgo } from "../dom.js";
import { icon } from "../icons.js";
import { live } from "../live.js";
import { hasMetrics, shareBar } from "./common.js";

// URL sort value -> table column
const SORTS = { memory: "rss_mb", cpu: "cpu_percent", growth: "growth_mb_per_min" };
const OTHER = "System & other";

export default {
  path: "/apps",
  title: "Apps",
  subtitle: "Which apps use this machine's memory and CPU, and which ones are growing.",
  iconName: "apps",
  usesRange: true,

  mount(root, { thresholds: t, params, setParams, me }) {
    if (!hasMetrics("cpu.")) {
      root.append(emptyState({
        iconName: "apps",
        title: "System metrics are switched off",
        body: "PulseOps was started with --no-collect. Start it without that flag to see the apps on this machine.",
        code: "pulseops run",
      }));
      return {};
    }

    const filters = {
      sort: SORTS[params.get("sort")] ? params.get("sort") : "memory",
      growing: params.get("growing") === "1",
      q: params.get("q") || "",
    };
    let data = null;
    let loading = null;

    const tiles = {
      memory: statTile({ metric: "mem.percent", label: "Memory used", iconName: "memory", unit: "%", threshold: t["mem.percent"],
        note: () => (data?.used_mb ? `${formatMB(data.used_mb)} of ${formatMB(data.total_mb)}` : "") }),
      biggest: statTile({ metric: "biggest", label: "Biggest app", iconName: "server", spark: false,
        format: () => biggest()?.app ?? "–", note: () => formatMB(biggest()?.rss_mb) }),
      fastest: statTile({ metric: "fastest", label: "Fastest growing", iconName: "trend", spark: false,
        format: () => fastest()?.app ?? "Nothing growing",
        note: () => (fastest() ? `${growthText(fastest().growth_mb_per_min)} · Growing` : "No app is rising steadily") }),
      other: statTile({ metric: "other", label: OTHER, iconName: "layout", spark: false,
        format: () => formatMB(data?.other_mb), note: () => "Not counted per app" }),
    };

    const search = searchBox({ placeholder: "Search apps", value: filters.q, onInput: (q) => apply({ q }) });
    const sortHolder = h("div", { class: "contents" });
    const renderSortChips = () => sortHolder.replaceChildren(chipGroup({
      label: "Sort by", value: filters.sort, onChange: (sort) => {
        table.setSort(SORTS[sort]);
        apply({ sort });
      },
      options: [{ value: "memory", label: "Memory" }, { value: "cpu", label: "CPU" }, { value: "growth", label: "Growth" }],
    }));
    const growingChips = chipGroup({ label: "Show", value: filters.growing ? "1" : "", onChange: (v) => apply({ growing: v === "1" }),
      options: [{ value: "", label: "All apps" }, { value: "1", label: "Growing", swatch: "--warn" }] });
    renderSortChips();

    const unreadable = h("div", { class: "alert info", role: "status", hidden: true }, icon("info"), h("span"));
    const table = dataTable({
      sortKey: SORTS[filters.sort],
      empty: "No apps match.",
      onSort: (key) => {
        const sort = Object.keys(SORTS).find((s) => SORTS[s] === key);
        if (!sort) return;
        filters.sort = sort;
        saveParams();
        renderSortChips();
      },
      columns: [
        { key: "app", label: "App", sortable: true, render: (r) => (r.other
          ? h("span", { class: "faint", text: OTHER })
          : h("button", { type: "button", class: "link-btn", text: r.app, title: `Details for ${r.app}`, onClick: () => openDetails(r.app, me) })) },
        { key: "processes", label: "Procs", sortable: true, align: "right", render: (r) => (r.other ? "–" : String(r.processes)) },
        { key: "rss_mb", label: "Memory", sortable: true, align: "right", render: (r) => h("div", { class: "mem-cell" },
          h("span", { text: formatMB(r.rss_mb) }), shareBar(r.mem_percent / maxPercent()),
          h("span", { class: "faint", text: `${formatValue(r.mem_percent, "", 0)}%` })) },
        { key: "growth_mb_per_min", label: "Growth (15 min)", sortable: true, render: (r) => (r.other ? "" : h("span", { class: "growth" },
          h("span", { class: "num", text: Number.isFinite(r.growth_mb_per_min) ? growthText(r.growth_mb_per_min) : "–" }),
          r.growing && badge("warning", "Growing"))) },
        { key: "cpu_percent", label: "CPU", sortable: true, align: "right", render: (r) => (r.other ? "" : `${formatValue(r.cpu_percent, "%", 1)}%`) },
        { key: "history", label: "Last 30 min", render: (r) => (r.other ? "" : spark(r)) },
      ],
    });
    const hint = h("p", { class: "card-note faint", text: "Memory is what each process holds in RAM (on macOS, the same "
      + "\u201cMemory\u201d figure as Activity Monitor, compressed memory included). Memory shared between processes is "
      + "counted once per process, so app totals can add up to more than the machine really uses." });
    const count = h("span", { class: "num" });
    const listCard = card({ title: "All apps", iconName: "apps", meta: count, body: null, className: "flush" });
    listCard.querySelector(".card-body").append(table.el);
    listCard.append(hint);

    const csv = downloadButton("Download this list (CSV)", () => {
      const query = new URLSearchParams({ sort: filters.sort });
      if (filters.growing) query.set("growing", "1");
      if (filters.q) query.set("q", filters.q);
      return `/api/apps/export?${query}`;
    }, "Export CSV");
    const toolbar = h("div", { class: "toolbar" }, search.el, sortHolder, growingChips, h("span", { class: "grow" }), csv);
    root.append(h("div", { class: "tiles" }, Object.values(tiles).map((tile) => tile.el)), toolbar, unreadable, listCard);

    function apply(change) {
      Object.assign(filters, change);
      saveParams();
      load();
    }

    function saveParams() {
      setParams({ sort: filters.sort === "memory" ? "" : filters.sort, growing: filters.growing ? "1" : "", q: filters.q });
    }

    async function load() {
      const query = new URLSearchParams({ sort: filters.sort, limit: 200 });
      if (filters.growing) query.set("growing", "1");
      if (filters.q) query.set("q", filters.q);
      const request = api(`/api/apps?${query}`);
      loading = request;
      const result = await request;
      if (loading !== request) return; // a newer request (filter change) is on its way
      data = result;
      render();
    }

    // Tiles cover every app; the live stream carries the biggest and the growing ones.
    const pool = () => live.apps?.items || (!filters.q && !filters.growing ? data?.items : null) || [];
    const biggest = () => [...pool()].sort((a, b) => b.rss_mb - a.rss_mb)[0];
    const fastest = () => pool().filter((a) => a.growing).sort((a, b) => b.growth_mb_per_min - a.growth_mb_per_min)[0];
    const maxPercent = () => Math.max(1, ...(data?.items || []).map((i) => i.mem_percent), otherPercent());
    const otherPercent = () => (data?.total_mb ? (100 * data.other_mb) / data.total_mb : 0);

    function render() {
      updateTiles();
      if (!data.ts) {
        table.setRows([]);
        count.textContent = "";
        listCard.querySelector("td").textContent = "Looking at processes… the first scan takes a few seconds.";
        return;
      }
      const n = data.unreadable;
      unreadable.hidden = !n;
      unreadable.lastChild.textContent = `${n} process${n === 1 ? " belongs" : "es belong"} to other users and ${n === 1 ? "isn't" : "aren't"} included. `
        + "Run PulseOps as an administrator to include them.";
      count.textContent = data.total > data.items.length ? `${data.items.length} of ${data.total} apps` : `${data.total} app${data.total === 1 ? "" : "s"}`;
      const rows = data.items.map((r) => ({ ...r, growth_mb_per_min: r.growth_mb_per_min ?? -Infinity }));
      // Unexplained memory is always shown, except when a search or filter is narrowing the list on purpose.
      const filtered = filters.q || filters.growing;
      table.setRows(rows, filtered ? [] : [{ other: true, app: OTHER, rss_mb: data.other_mb, mem_percent: otherPercent() }]);
    }

    function updateTiles() {
      tiles.memory.update(live.latest, live.history.get("mem.percent"));
      if (!data?.ts) return;
      tiles.biggest.update({ biggest: { value: biggest()?.rss_mb ?? 0 } });
      tiles.fastest.update({ fastest: { value: fastest()?.growth_mb_per_min ?? 0 } });
      tiles.fastest.el.classList.toggle("warning", Boolean(fastest()));
      tiles.other.update({ other: { value: data.other_mb } });
      for (const tile of [tiles.biggest, tiles.fastest]) {
        const value = tile.el.querySelector(".value");
        value.title = value.textContent; // names can be cut short with an ellipsis
      }
    }

    let seen = live.apps?.ts;
    function update() {
      if (live.apps?.ts !== seen) {
        seen = live.apps?.ts;
        load().catch(() => {});
      } else if (data) updateTiles();
    }

    async function reload() {
      await Promise.all([live.load(["mem.percent"]), load()]);
    }

    return { update, reload };
  },
};

function growthText(mbPerMin) {
  if (mbPerMin == null || !Number.isFinite(mbPerMin)) return "–";
  const sign = mbPerMin > 0.05 ? "+" : mbPerMin < -0.05 ? "−" : "";
  return `${sign}${formatValue(Math.abs(mbPerMin), "", Math.abs(mbPerMin) >= 10 ? 0 : 1)} MB/min`;
}

function spark(row) {
  const canvas = h("canvas", { class: "spark", "aria-hidden": "true" });
  const points = (row.history || []).map((v, i) => [i, v]);
  requestAnimationFrame(() => drawSparkline(canvas, points, row.growing ? "--warn" : "--accent"));
  return canvas;
}

/** A13: memory and CPU history of one app plus its processes. */
async function openDetails(app, me) {
  const isAdmin = me?.role === "admin";
  const memory = new LineChart({ label: `${app} memory`, unit: " MB", series: [{ metric: "rss_mb", label: "Memory" }] });
  const cpu = new LineChart({ label: `${app} CPU`, unit: "%", series: [{ metric: "cpu_percent", label: "CPU", color: "--violet" }] });
  memory.range = cpu.range = live.range;
  const procs = dataTable({
    sortKey: "rss_mb",
    empty: "This app has no running processes now.",
    columns: [
      { key: "pid", label: "PID", sortable: true, align: "right" },
      { key: "name", label: "Process", sortable: true, render: (p) => h("span", { class: "mono", text: p.name }) },
      { key: "rss_mb", label: "Memory", sortable: true, align: "right", render: (p) => formatMB(p.rss_mb) },
      { key: "cpu_percent", label: "CPU", sortable: true, align: "right", render: (p) => `${formatValue(p.cpu_percent, "%", 1)}%` },
      { key: "started_ts", label: "Started", sortable: true, render: (p) => (p.started_ts ? timeAgo(p.started_ts) : "–") },
      isAdmin && { key: "user", label: "User", sortable: true, render: (p) => p.user ?? "–" },
    ].filter(Boolean),
  });
  const status = h("p", { class: "faint", role: "status", text: "Loading…" });
  const body = h("div", { class: "app-details" },
    status,
    h("section", {}, h("h3", { text: "Memory" }), memory.el),
    h("section", {}, h("h3", { text: "CPU" }), cpu.el),
    h("section", {}, h("h3", { text: "Processes" }), procs.el));
  modal({ title: app, body, wide: true });

  try {
    const query = new URLSearchParams({ app, minutes: String(live.range / 60) });
    const [series, processes] = await Promise.all([
      api(`/api/apps/series?${query}`), api(`/api/apps/processes?${new URLSearchParams({ app })}`)]);
    memory.setData(series);
    cpu.setData(series);
    procs.setRows(processes);
    const total = processes.reduce((sum, p) => sum + p.rss_mb, 0);
    status.textContent = processes.length
      ? `${processes.length} process${processes.length === 1 ? "" : "es"} using ${formatMB(total)} now.`
      : "Not running now. The history below is what PulseOps recorded.";
  } catch (err) {
    status.textContent = err.message;
  }
}
