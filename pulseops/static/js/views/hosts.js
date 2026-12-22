import { api } from "../api.js";
import { badge, button, card, codeBlock, confirmDialog, dataTable, emptyState, field, modal, searchBox, toast,
  toggleSwitch, withBusy } from "../components.js";
import { formatValue, h, timeAgo } from "../dom.js";
import { icon } from "../icons.js";
import { metricBoard, shareBar } from "./common.js";

const REFRESH_MS = 15_000;
const STATUS = {
  online: ["ok", "Online"], offline: ["critical", "Offline"], waiting: ["", "Waiting"],
  disabled: ["", "Off"], "no data": ["", "No data"],
};
const PLATFORM = { darwin: "macOS", linux: "Linux", win32: "Windows", other: "Other" };

export default {
  path: "/hosts",
  title: "Hosts",
  subtitle: "This machine and the others that send their metrics here.",
  iconName: "monitor",
  usesRange: true,

  mount(root, ctx) {
    const host = ctx.params.get("host");
    return host ? hostDetails(root, host, ctx) : hostList(root, ctx);
  },
};

function statusBadge(status) {
  const [kind, text] = STATUS[status] || ["", status];
  return badge(kind, text);
}

function percentCell(value) {
  if (value == null) return h("span", { class: "faint", text: "–" });
  return h("div", { class: "mem-cell" }, h("span", { text: `${formatValue(value, "%", 0)}%` }), shareBar(value / 100,
    value >= 90 ? "critical" : value >= 75 ? "warning" : ""));
}

function hostList(root, { me, params, setParams }) {
  const isAdmin = me.role === "admin";
  let hosts = [];
  let query = params.get("q") || "";
  const table = dataTable({
    sortKey: "name",
    sortDir: "asc",
    empty: "No hosts match.",
    columns: [
      { key: "name", label: "Host", sortable: true, render: (r) => h("div", { class: "rule-cell" },
        h("a", { href: r.local ? "#/system" : `#/hosts?host=${encodeURIComponent(r.name)}`, text: r.name }),
        r.local && h("span", { class: "tag", text: "this machine" })) },
      { key: "status", label: "Status", sortable: true, render: (r) => statusBadge(r.status) },
      { key: "cpu.percent", label: "CPU", sortable: true, render: (r) => percentCell(r["cpu.percent"]) },
      { key: "mem.percent", label: "Memory", sortable: true, render: (r) => percentCell(r["mem.percent"]) },
      { key: "disk.percent", label: "Disk", sortable: true, render: (r) => percentCell(r["disk.percent"]) },
      { key: "last_seen_ts", label: "Last data", sortable: true, render: (r) => h("span", { class: "muted",
        text: r.last_seen_ts ? timeAgo(r.last_seen_ts) : "Never" }) },
      { key: "platform", label: "System", render: (r) => h("span", { class: "muted", text: PLATFORM[r.platform] || "–" }) },
      ...(isAdmin ? [{ key: "actions", label: "", align: "right", render: actions }] : []),
    ],
  });
  const search = searchBox({ placeholder: "Search hosts", value: query, onInput: (q) => {
    query = q;
    setParams({ q });
    render();
  } });
  const add = isAdmin && button({ label: "Add host", iconName: "plus", kind: "primary", onClick: addHost });
  const listCard = card({ title: "All hosts", iconName: "monitor", body: h("div", { class: "toolbar card-toolbar" },
    search.el, h("span", { class: "grow" }), add), className: "flush" });
  listCard.append(table.el, h("p", { class: "card-note faint", text: "A host is offline when it hasn't sent anything "
    + "for 90 seconds; that opens a “stopped reporting” incident. Each host gets its own CPU, memory and disk "
    + "rules, which admins can change under Settings." }));
  root.append(listCard);

  function actions(r) {
    if (r.local) return "";
    return h("div", { class: "host-actions" },
      toggleSwitch({ checked: r.enabled, label: `${r.name} on`, onChange: (on, input) => setEnabled(r, on, input) }),
      button({ iconName: "key", kind: "ghost", size: "sm", title: `New token for ${r.name}`, onClick: () => rotate(r) }),
      button({ iconName: "trash", kind: "ghost", size: "sm", title: `Remove ${r.name}`, onClick: () => remove(r) }));
  }

  async function load() {
    hosts = await api("/api/hosts");
    render();
  }

  function render() {
    const q = query.toLowerCase();
    table.setRows(hosts.filter((r) => r.name.toLowerCase().includes(q)));
  }

  async function setEnabled(r, on, input) {
    try {
      await api(`/api/agents/${r.id}`, { method: "PATCH", body: { enabled: on } });
      toast(on ? `${r.name} is on` : `${r.name} is off: its data is ignored and its incidents close`);
      load();
    } catch (err) {
      input.checked = !on;
      toast(err.message, "error");
    }
  }

  async function rotate(r) {
    const ok = await confirmDialog({ title: `New token for ${r.name}?`, confirmLabel: "Make new token",
      message: "The current token stops working at once. Put the new one on the host before it can send again." });
    if (!ok) return;
    try {
      const { token } = await api(`/api/agents/${r.id}/token`, { method: "POST" });
      showSetup(r.name, token);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function remove(r) {
    const ok = await confirmDialog({ title: `Remove ${r.name}?`, danger: true, confirmLabel: "Remove host",
      message: "Its token stops working and its open incidents close. Its past data is deleted after the usual "
        + "retention time." });
    if (!ok) return;
    try {
      await api(`/api/agents/${r.id}`, { method: "DELETE" });
      toast(`Removed ${r.name}`);
      load();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function addHost() {
    const name = field({ id: "host-name", label: "Host name", hint: "As it should appear here, e.g. web-1. Letters, digits, . _ -",
      input: h("input", { class: "input", autocomplete: "off", maxlength: "40", required: true }) });
    const submit = button({ label: "Add host", kind: "primary", type: "submit" });
    const form = h("form", { class: "form-grid", novalidate: true, id: "add-host-form" }, name.el);
    const dialog = modal({ title: "Add a host", body: form, actions: [button({ label: "Cancel", onClick: () => dialog.close() }), submit] });
    submit.setAttribute("form", "add-host-form");
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      name.setError("");
      withBusy(submit, async () => {
        try {
          const { agent, token } = await api("/api/agents", { method: "POST", body: { name: name.input.value.trim() } });
          dialog.close();
          showSetup(agent.name, token);
          load();
        } catch (err) {
          name.setError(err.fields.length ? "Use letters, digits, . _ - (up to 40)." : err.message);
          name.input.focus();
        }
      });
    });
  }

  load();
  const timer = setInterval(() => load().catch(() => {}), REFRESH_MS);
  return { destroy: () => clearInterval(timer) };
}

/** How to start the agent on the new host. The token is shown this once. */
function showSetup(name, token) {
  const server = window.location.origin;
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname);
  const steps = h("ol", { class: "steps" },
    h("li", {}, h("p", { text: `On ${name}, install PulseOps the same way as on this machine.` })),
    h("li", {}, h("p", { text: "Put the token in the .env file next to it (and keep that file private):" }),
      codeBlock(`PULSEOPS_AGENT_TOKEN=${token}`)),
    h("li", {}, h("p", { text: "Start the agent:" }), codeBlock(`pulseops agent --server ${server}`)));
  const body = h("div", { class: "form-grid" },
    h("div", { class: "alert info" }, icon("key"), h("span", { text: "Copy the token now: it is shown only once. You can make a new one later." })),
    steps);
  if (window.location.protocol !== "https:" && !local) {
    body.append(h("div", { class: "alert" }, icon("alert"), h("span", {
      text: "Agents only send over https:// (or to localhost), so their token can't be read on the way. Put this server behind HTTPS first." })));
  }
  modal({ title: `Connect ${name}`, body, wide: true });
}

/** One host's charts, like the System page but for its metrics. */
function hostDetails(root, name, { thresholds: t }) {
  const m = (key) => `agent:${name}/${key}`;
  const status = h("span");
  const head = h("div", { class: "toolbar" }, h("a", { href: "#/hosts", class: "btn ghost sm" }, icon("arrowLeft", { size: 14 }), "All hosts"),
    h("span", { class: "grow" }), status);
  const board = metricBoard({
    tiles: [
      { metric: m("cpu.percent"), label: "CPU", iconName: "cpu", unit: "%", threshold: t["cpu.percent"] },
      { metric: m("mem.percent"), label: "Memory", iconName: "memory", unit: "%", threshold: t["mem.percent"] },
      { metric: m("disk.percent"), label: "Disk", iconName: "disk", unit: "%", threshold: t["disk.percent"] },
      { metric: m("load.1m"), label: "Load (1 min)", iconName: "gauge" },
      { metric: m("net.recv_kbps"), label: "Network in", iconName: "network", unit: "KB/s" },
    ],
    charts: [
      { title: `CPU on ${name}`, iconName: "cpu", unit: "%", max: 100, threshold: t["cpu.percent"], series: [{ metric: m("cpu.percent"), label: "CPU" }] },
      { title: `Memory on ${name}`, iconName: "memory", unit: "%", max: 100, threshold: t["mem.percent"],
        series: [{ metric: m("mem.percent"), label: "Memory" }, { metric: m("mem.pressure"), label: "Pressure" }] },
      { title: `Disk on ${name}`, iconName: "disk", unit: "%", max: 100, threshold: t["disk.percent"], series: [{ metric: m("disk.percent"), label: "Used" }] },
      { title: `Network on ${name}`, iconName: "network", unit: " KB/s",
        series: [{ metric: m("net.recv_kbps"), label: "In" }, { metric: m("net.sent_kbps"), label: "Out" }] },
    ],
  });
  const empty = emptyState({ iconName: "monitor", title: `Nothing from ${name} yet`,
    body: "Its charts appear once the agent has sent data. Check the agent's output if this stays empty." });
  root.querySelector(".page-head h1").textContent = name;
  root.append(head, board.tilesEl, board.chartsEl, empty);

  async function refreshStatus() {
    const host = (await api("/api/hosts")).find((x) => x.name === name);
    status.replaceChildren(host ? statusBadge(host.status) : badge("", "Unknown host"));
    empty.hidden = Boolean(host?.last_seen_ts);
  }
  refreshStatus();
  const timer = setInterval(() => refreshStatus().catch(() => {}), REFRESH_MS);
  return { update: board.update, reload: board.load, destroy: () => clearInterval(timer) };
}
