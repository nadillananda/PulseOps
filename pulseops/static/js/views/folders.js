// "Where the disk space goes": folder sizes and how much each grew. Shown on the System page.
import { api } from "../api.js";
import { button, card, codeBlock, dataTable, searchBox } from "../components.js";
import { formatMB, formatValue, h, timeAgo } from "../dom.js";
import { icon } from "../icons.js";
import { shareBar } from "./common.js";

const MB = 1024 * 1024;
const REFRESH_MS = 60_000;
const SHOWN = 20; // biggest folders shown until "Show all" or a search

export function folderCard(me) {
  let data = null;
  let query = "";
  let showAll = false;
  const meta = h("span");
  const summary = h("p", { class: "muted folder-summary" });
  const table = dataTable({
    sortKey: "bytes",
    empty: "No folders measured yet.",
    columns: [
      { key: "folder", label: "Folder", sortable: true, render: (r) => h("span", { class: "mono", text: r.folder }) },
      { key: "bytes", label: "Size", sortable: true, align: "right", render: (r) => h("div", { class: "mem-cell" },
        h("span", { text: formatMB(r.bytes / MB) }), shareBar(r.bytes / largest())) },
      { key: "growth_bytes", label: "Change (24 h)", sortable: true, align: "right", render: changeCell },
      { key: "files", label: "Files", sortable: true, align: "right", render: (r) => formatValue(r.files, "", 0) },
    ],
  });
  const search = searchBox({ placeholder: "Search folders", onInput: (q) => { query = q.toLowerCase(); render(); } });
  const tools = h("div", { class: "toolbar card-toolbar" }, search.el, h("span", { class: "grow" }),
    me?.role === "admin" && button({ label: "Free up space", iconName: "trash", size: "sm",
      onClick: () => { window.location.hash = "#/cleanup"; } }));
  const more = button({ label: "Show all", size: "sm", kind: "ghost", onClick: () => { showAll = true; render(); } });
  const notes = h("div", { class: "card-note faint folder-notes" });
  const el = card({ title: "Where the disk space goes", iconName: "disk", meta, body: null, className: "flush wide" });
  el.querySelector(".card-body").append(tools, summary, table.el, h("div", { class: "list-foot" }, more));
  el.append(notes);

  const largest = () => Math.max(1, ...(data?.items || []).map((i) => i.bytes));

  function changeCell(r) {
    if (r.growth_bytes == null) return h("span", { class: "faint", text: "–", title: "Needs an hour of history" });
    const mb = r.growth_bytes / MB;
    if (Math.abs(mb) < 1) return h("span", { class: "faint", text: "no change" });
    const text = `${mb > 0 ? "+" : "−"}${formatMB(Math.abs(mb))}`;
    const recent = r.since_ts > Date.now() / 1000 - 23 * 3600;
    return h("span", { class: mb >= 1024 ? "warn-text" : "", text: recent ? `${text} (${timeAgo(r.since_ts).replace(" ago", "")})` : text });
  }

  function render() {
    if (!data) return;
    if (!data.enabled) {
      el.querySelector(".card-body").replaceChildren(h("div", { class: "empty" },
        h("div", { class: "ring" }, icon("disk", { size: 24 })),
        h("h3", { text: "Folder sizes are switched off" }),
        h("p", { text: "Turn them on to see which folders fill the disk." }),
        codeBlock("PULSEOPS_FOLDER_SCAN=1")));
      return;
    }
    meta.textContent = data.running
      ? `Measuring… ${data.remaining} folder${data.remaining === 1 ? "" : "s"} to go`
      : data.cycle_finished ? `Measured ${timeAgo(data.cycle_finished)} · every ${Math.round(data.interval_s / 60)} min` : "";
    const listed = data.items.reduce((sum, i) => sum + i.bytes, 0);
    summary.textContent = data.disk.used_gb == null ? ""
      : `${formatMB(data.disk.used_gb * 1024)} of ${formatMB(data.disk.total_gb * 1024)} used on this disk. `
        + `The folders below hold ${formatMB(listed / MB)}; the rest is the system, apps and other users.`;
    const matching = data.items.filter((i) => i.folder.toLowerCase().includes(query));
    const limited = !showAll && !query && matching.length > SHOWN;
    table.setRows(limited ? matching.slice(0, SHOWN) : matching);
    more.hidden = !limited;
    more.lastChild.textContent = `Show all ${matching.length}`;
    notes.replaceChildren(...[
      h("p", { text: "Folders of 1 MB or more. Only folder names are shown, never files." }),
      data.skipped.length ? h("p", { text: `Skipped so macOS doesn't ask for permission: ${data.skipped.slice(0, 8).join(", ")}`
        + `${data.skipped.length > 8 ? ` and ${data.skipped.length - 8} more` : ""}. To include some, list them in .env:` }) : null,
      data.skipped.length ? codeBlock("PULSEOPS_DISK_FOLDERS=~/Downloads,~/Documents") : null,
      data.unreadable ? h("p", { text: `${data.unreadable} item${data.unreadable === 1 ? "" : "s"} couldn't be read.` }) : null,
    ].filter(Boolean)); // replaceChildren would print a null as text
  }

  async function load() {
    data = await api("/api/disk/folders");
    render();
  }

  load();
  const timer = setInterval(() => load().catch(() => {}), REFRESH_MS);
  return { el, destroy: () => clearInterval(timer) };
}
