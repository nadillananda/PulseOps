import { api } from "../api.js";
import { button, card, confirmDialog, emptyState, statTile, toast, withBusy } from "../components.js";
import { clockTime, formatMB, h, timeAgo } from "../dom.js";
import { icon } from "../icons.js";

const SHOW_FIRST = 100; // rows per category before "Show all"
const POLL_MS = 2000;

export default {
  path: "/cleanup",
  title: "Cleanup",
  subtitle: "Free disk space: caches, old logs, old downloads and screenshots. Everything goes to the Trash first.",
  iconName: "trash",

  mount(root) {
    let data = null;
    let poll = null;
    const selected = new Set();
    const expanded = new Set();

    const scanBtn = button({ label: "Scan", iconName: "search", kind: "primary", onClick: () => withBusy(scanBtn, startScan) });
    const scanned = h("span", { class: "faint" });
    const actions = h("div", { class: "actions" }, scanned, scanBtn);
    const status = h("div", { class: "alert info", role: "status", hidden: true });
    const tilesEl = h("div", { class: "tiles" });
    const body = h("div", { class: "stack" });
    const count = h("b", { class: "num" });
    const trashBtn = button({ label: "Move to Trash", iconName: "trash", kind: "danger solid", onClick: () => moveSelected() });
    const bar = h("div", { class: "selection-bar", role: "region", "aria-label": "Selection", hidden: true },
      count, h("span", { class: "grow" }), button({ label: "Clear", kind: "ghost", size: "sm", onClick: () => {
        selected.clear();
        refreshSelection();
      } }), trashBtn);
    root.append(status, tilesEl, body, bar);

    async function load() {
      data = await api("/api/cleanup");
      if (data.enabled && data.can_clean && !actions.isConnected) root.querySelector(".page-head").append(actions);
      for (const id of [...selected]) if (!data.items?.some((i) => i.id === id)) selected.delete(id);
      render();
      clearTimeout(poll);
      if (data.status === "scanning") poll = setTimeout(() => load().catch(() => {}), POLL_MS);
    }

    async function startScan() {
      await api("/api/cleanup/scan", { method: "POST" });
      await load();
    }

    function render() {
      if (!data.enabled) {
        body.replaceChildren(emptyState({ iconName: "trash", title: "Cleanup is turned off",
          body: "It was disabled with PULSEOPS_CLEANUP=0. Remove that setting and restart to use it." }));
        return;
      }
      const busy = data.status === "scanning";
      scanBtn.disabled = busy;
      scanned.textContent = data.finished_ts ? `Last scan ${timeAgo(data.finished_ts)}` : "";
      status.hidden = !busy && data.status !== "failed";
      status.className = data.status === "failed" ? "alert" : "alert info";
      status.replaceChildren(icon(data.status === "failed" ? "alert" : "clock"),
        h("span", { text: data.status === "failed" ? "The last scan failed. Try again; details are in the server log."
          : "Scanning caches, logs, downloads and screenshots… this can take a minute." }));

      if (!data.finished_ts && !busy) {
        tilesEl.replaceChildren();
        body.replaceChildren(emptyState({ iconName: "trash", title: "Find space to free",
          body: data.can_clean ? "Scan looks through caches, old logs, old downloads and screenshots. It only reads; "
            + "nothing is moved until you choose it." : "An admin can run a scan to see how much space can be freed." }));
        bar.hidden = true;
        return;
      }
      renderTiles();
      if (!data.can_clean) {
        body.replaceChildren(card({ title: "What can be freed", iconName: "trash", className: "flush",
          body: h("ul", { class: "category-list" }, data.categories.map((c) => h("li", {},
            h("div", {}, h("b", { text: c.label }), h("p", { class: "faint", text: c.description })),
            h("span", { class: "num", text: `${formatBytes(c.size)} · ${c.count}` })))) }),
        h("p", { class: "faint", text: "Only admins can see the files themselves and move them to the Trash." }));
        return;
      }
      body.replaceChildren(...data.categories.filter((c) => c.count).map(categoryCard), historyCard());
      refreshSelection();
      if (!data.categories.some((c) => c.count)) {
        body.prepend(emptyState({ iconName: "checkCircle", title: "Nothing to clean up", body: "No caches, old logs, old downloads or screenshots were found." }));
      }
    }

    // Ticking a box only updates the selection, so the gallery's images aren't loaded again.
    function refreshSelection() {
      const items = data.items.filter((i) => selected.has(i.id));
      const size = items.reduce((sum, i) => sum + i.size, 0);
      bar.hidden = !items.length;
      count.textContent = `${items.length} selected · ${formatBytes(size)}`;
      for (const box of body.querySelectorAll("input[data-id]")) {
        box.checked = selected.has(box.dataset.id);
        box.closest(".shot")?.classList.toggle("picked", box.checked);
      }
      for (const box of body.querySelectorAll("input[data-category]")) {
        box.checked = data.items.filter((i) => i.category === box.dataset.category).every((i) => selected.has(i.id));
      }
    }

    function renderTiles() {
      const specs = [{ id: "total", label: "Can be freed", iconName: "trash", size: data.total_size,
        note: `${data.categories.reduce((n, c) => n + c.count, 0)} items` }]
        .concat(data.categories.map((c) => ({ id: c.id, label: c.label, iconName: ICONS[c.id], size: c.size,
          note: `${c.count} item${c.count === 1 ? "" : "s"}` })));
      tilesEl.replaceChildren(...specs.map((s) => {
        const tile = statTile({ metric: s.id, label: s.label, iconName: s.iconName, spark: false,
          format: () => formatBytes(s.size), note: () => s.note });
        tile.update({ [s.id]: { value: s.size } });
        return tile.el;
      }));
    }

    function categoryCard(category) {
      const items = data.items.filter((i) => i.category === category.id);
      const all = items.every((i) => selected.has(i.id));
      const meta = [h("span", { class: "num", text: formatBytes(category.size) })];
      if (category.select_all) {
        const box = h("input", { type: "checkbox", checked: all, "aria-label": `Select all ${category.label}`,
          dataset: { category: category.id } });
        box.addEventListener("change", () => {
          for (const i of items) box.checked ? selected.add(i.id) : selected.delete(i.id);
          refreshSelection();
        });
        meta.push(h("label", { class: "check" }, box, "Select all"));
      }
      const shown = expanded.has(category.id) ? items : items.slice(0, SHOW_FIRST);
      const content = category.gallery ? gallery(shown) : table(shown, category);
      const more = items.length > shown.length && button({ label: `Show all ${items.length}`, size: "sm", onClick: () => {
        expanded.add(category.id);
        render();
      } });
      const el = card({ title: category.label, iconName: ICONS[category.id], meta, className: "flush",
        body: h("div", {}, h("p", { class: "card-intro faint", text: category.description }), content, more && h("div", { class: "list-foot" }, more)) });
      return el;
    }

    function checkbox(item) {
      const box = h("input", { type: "checkbox", checked: selected.has(item.id), "aria-label": `Select ${item.name}`,
        dataset: { id: item.id } });
      box.addEventListener("change", () => {
        box.checked ? selected.add(item.id) : selected.delete(item.id);
        refreshSelection();
      });
      return box;
    }

    function table(items, category) {
      const usedLabel = category.id === "downloads" ? "Last opened" : "Last changed";
      const rows = items.map((i) => h("tr", {},
        h("td", { class: "pick" }, checkbox(i)),
        h("td", {}, h("div", { class: "file-name", text: i.name }), h("div", { class: "file-path faint", text: i.where, title: i.where })),
        h("td", { class: "right num", text: `${i.approx ? "≥ " : ""}${formatBytes(i.size)}` }),
        h("td", { class: "faint nowrap", text: timeAgo(i.used_ts) })));
      return h("div", { class: "table-wrap" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", {}, h("span", { class: "sr-only", text: "Select" })), h("th", { text: "Item" }),
          h("th", { class: "right", text: "Size" }), h("th", { text: usedLabel }))),
        h("tbody", {}, rows)));
    }

    function gallery(items) {
      return h("div", { class: "gallery" }, items.map((i) => {
        const pic = i.image
          ? h("img", { src: `/api/cleanup/image/${i.id}`, alt: i.name, loading: "lazy", decoding: "async" })
          : h("div", { class: "thumb-icon" }, icon(i.video ? "play" : "inbox", { size: 28 }));
        const box = checkbox(i);
        const figure = h("label", { class: selected.has(i.id) ? "shot picked" : "shot" },
          h("div", { class: "thumb" }, pic, h("span", { class: "shot-check" }, box)),
          h("span", { class: "shot-name", text: i.name, title: i.where }),
          h("span", { class: "faint num", text: `${formatBytes(i.size)} · ${clockTime(i.modified_ts, true)}` }));
        return figure;
      }));
    }

    function historyCard() {
      const list = h("div", { class: "table-wrap" }, h("p", { class: "card-intro faint", text: "Loading…" }));
      api("/api/cleanup/history").then((rows) => {
        list.replaceChildren(rows.length ? h("table", {},
          h("thead", {}, h("tr", {}, h("th", { text: "Moved" }), h("th", { text: "Item" }), h("th", { class: "right", text: "Size" }), h("th", { text: "By" }))),
          h("tbody", {}, rows.slice(0, 20).map((r) => h("tr", {},
            h("td", { class: "faint nowrap", text: timeAgo(r.ts) }),
            h("td", {}, h("div", { class: "file-path", text: r.path, title: r.path })),
            h("td", { class: "right num", text: formatBytes(r.size) }),
            h("td", { text: r.username })))))
          : h("p", { class: "card-intro faint", text: "Nothing moved yet." }));
      }).catch(() => list.replaceChildren(h("p", { class: "card-intro faint", text: "History couldn't be loaded." })));
      return card({ title: "Recently moved to the Trash", iconName: "clock", className: "flush",
        meta: h("span", { text: "Restore from the Trash until you empty it" }), body: list });
    }

    async function moveSelected() {
      const items = data.items.filter((i) => selected.has(i.id));
      const size = items.reduce((sum, i) => sum + i.size, 0);
      const caches = items.some((i) => i.category === "caches");
      const ok = await confirmDialog({
        title: `Move ${items.length} item${items.length === 1 ? "" : "s"} to the Trash?`,
        message: `${formatBytes(size)} will be moved to the Trash. You can put things back from the Trash until you empty it; `
          + `the space is freed when you do.${caches ? " Quit apps whose caches you selected first." : ""}`,
        confirmLabel: "Move to Trash", danger: true,
      });
      if (!ok) return;
      await withBusy(trashBtn, async () => {
        const result = await api("/api/cleanup/trash", { method: "POST", body: { ids: items.map((i) => i.id) } });
        for (const id of result.moved) selected.delete(id);
        if (result.moved.length) {
          toast(`Moved ${result.moved.length} item${result.moved.length === 1 ? "" : "s"} (${formatBytes(result.freed)}) to the Trash.`);
        }
        if (result.failed.length) toast(`${result.failed.length} not moved. ${result.failed[0].reason}`, "error");
        await load();
      }).catch((err) => toast(err.message, "error"));
    }

    return {
      reload: load,
      destroy: () => clearTimeout(poll),
    };
  },
};

const ICONS = { caches: "layout", developer: "terminal", logs: "inbox", downloads: "arrowRight", screenshots: "eye" };

function formatBytes(bytes) {
  if (bytes == null) return "–";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return formatMB(bytes / 1024 / 1024);
}
