import { api } from "../api.js";
import { button, card, chipGroup, emptyState, searchBox, withBusy } from "../components.js";
import { h } from "../dom.js";
import { live } from "../live.js";
import { incidentItem } from "./common.js";

const PAGE_SIZE = 25;

export default {
  path: "/incidents",
  title: "Incidents",
  subtitle: "Every alert and prediction, newest first. Select one for details.",
  iconName: "alert",

  mount(root, { params, setParams }) {
    const filters = {
      status: params.get("status") || "open",
      severity: params.get("severity") || "",
      source: params.get("source") || "",
      q: params.get("q") || "",
    };
    let items = [];
    let total = 0;
    let seenOpen = "";

    const search = searchBox({ placeholder: "Search incidents", value: filters.q, onInput: (q) => apply({ q }) });
    const toolbar = h("div", { class: "toolbar" },
      search.el,
      chipGroup({ label: "Status", value: filters.status, onChange: (status) => apply({ status }), options: [
        { value: "open", label: "Open" }, { value: "resolved", label: "Resolved" }, { value: "all", label: "All" }] }),
      chipGroup({ label: "Severity", value: filters.severity, onChange: (severity) => apply({ severity }), options: [
        { value: "", label: "Any severity" },
        { value: "critical", label: "Critical", swatch: "--crit" },
        { value: "warning", label: "Warning", swatch: "--warn" }] }),
      chipGroup({ label: "Source", value: filters.source, onChange: (source) => apply({ source }), options: [
        { value: "", label: "All sources" }, { value: "system", label: "System" },
        { value: "api", label: "API" }, { value: "database", label: "Database" },
        { value: "services", label: "Services" }, { value: "hosts", label: "Hosts" }] }));

    const count = h("span", { class: "num" });
    const list = h("div", { class: "incident-list", "aria-live": "polite" });
    const more = button({ label: "Load more", size: "sm" });
    const shown = h("span", { class: "faint" });
    const foot = h("div", { class: "list-foot" }, shown, h("span", { class: "grow" }), more);
    const results = card({ title: "Results", iconName: "inbox", meta: count, body: null, className: "flush" });
    results.querySelector(".card-body").append(list);
    results.append(foot);
    root.append(toolbar, results);

    more.addEventListener("click", () => withBusy(more, () => load(true)));

    function apply(change) {
      Object.assign(filters, change);
      setParams(filters);
      load();
    }

    async function load(append = false) {
      const query = new URLSearchParams({ status: filters.status, limit: PAGE_SIZE, offset: append ? items.length : 0 });
      for (const key of ["severity", "source", "q"]) if (filters[key]) query.set(key, filters[key]);
      const data = await api(`/api/incidents?${query}`);
      items = append ? items.concat(data.items) : data.items;
      total = data.total;
      render();
    }

    function render() {
      count.textContent = `${total} incident${total === 1 ? "" : "s"}`;
      shown.textContent = items.length ? `Showing ${items.length} of ${total}` : "";
      more.hidden = items.length >= total;
      foot.hidden = !items.length;
      if (items.length) {
        list.replaceChildren(...items.map((i) => incidentItem(i, { expandable: true })));
        return;
      }
      const filtered = filters.q || filters.severity || filters.source || filters.status !== "all";
      const reset = button({ label: "Show all incidents", size: "sm", onClick: () => {
        window.location.hash = "#/incidents?status=all";
      } });
      list.replaceChildren(filtered
        ? emptyState({ iconName: "search", title: "No incidents match", body: "Try another search or loosen the filters." })
        : emptyState({ iconName: "checkCircle", title: "No incidents yet",
          body: "When a metric breaks a limit, or is predicted to, it shows up here." }));
      if (filtered) list.firstChild.append(reset);
    }

    // Refresh when the set of open incidents changes on the live stream.
    function update() {
      const signature = live.incidents.map((i) => `${i.id}:${i.updated_ts}`).join(",");
      if (signature !== seenOpen) {
        seenOpen = signature;
        if (filters.status !== "resolved") load();
      }
    }

    seenOpen = live.incidents.map((i) => `${i.id}:${i.updated_ts}`).join(",");
    load();
    return { update };
  },
};
