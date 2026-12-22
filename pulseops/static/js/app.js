// App shell: sidebar, top bar, hash router and command palette.
import { api, setCsrfToken } from "./api.js";
import { button, chipGroup, modal, searchBox, toast } from "./components.js";
import { h } from "./dom.js";
import { icon } from "./icons.js";
import { live } from "./live.js";
import account from "./views/account.js";
import apiView from "./views/api-view.js";
import apps from "./views/apps.js";
import cleanup from "./views/cleanup.js";
import database from "./views/database.js";
import hosts from "./views/hosts.js";
import incidents from "./views/incidents.js";
import overview from "./views/overview.js";
import services from "./views/services.js";
import settings from "./views/settings.js";
import system from "./views/system.js";
import users from "./views/users.js";

const NAV = [
  { group: "Monitor", views: [overview, system, hosts, apps, apiView, database, services, incidents] },
  { group: "Manage", views: [cleanup, users, settings, account] },
];
const VIEWS = NAV.flatMap((g) => g.views);
const RANGES = [
  { value: 900, label: "15m" }, { value: 3600, label: "1h" }, { value: 21600, label: "6h" }, { value: 86400, label: "24h" },
];

const ctx = { me: null, thresholds: {} };
const ui = {};
let current = null; // { view, handle }

async function boot() {
  const me = await api("/api/auth/me");
  setCsrfToken(me.csrf_token);
  ctx.me = me.user;
  const [rules] = await Promise.all([api("/api/rules"), live.loadLatest()]);
  ctx.thresholds = Object.fromEntries(rules.filter((r) => r.threshold != null).map((r) => [r.metric, r.threshold]));
  ctx.signOut = signOut;

  buildShell();
  live.addEventListener("update", () => {
    current?.handle.update?.();
    updateBadges();
  });
  live.addEventListener("range", () => current?.handle.reload?.());
  live.addEventListener("status", renderLiveStatus);
  live.start();
  window.addEventListener("hashchange", route);
  route();
}

function buildShell() {
  const collapsed = localStorage.getItem("pulseops.nav") === "collapsed";
  ui.shell = document.getElementById("app");
  ui.shell.classList.toggle("collapsed", collapsed);
  ui.links = new Map();

  const nav = h("nav", { "aria-label": "Main" });
  for (const { group, views } of NAV) {
    const visible = views.filter((v) => !v.adminOnly || ctx.me.role === "admin");
    if (!visible.length) continue;
    nav.append(h("div", { class: "nav-group", text: group }));
    for (const view of visible) {
      const count = view === incidents ? h("span", { class: "count", hidden: true }) : null;
      const dot = view === incidents ? h("span", { class: "dot", hidden: true }) : null;
      const link = h("a", { class: "nav-item", href: `#${view.path}`, title: view.title },
        icon(view.iconName, { size: 18 }), h("span", { text: view.title }), count, dot);
      ui.links.set(view.path, link);
      if (count) Object.assign(ui, { count, dot });
      nav.append(link);
    }
  }
  const collapseBtn = button({ iconName: "sidebar", kind: "ghost", size: "sm", title: "Collapse sidebar", onClick: toggleNav });
  collapseBtn.classList.add("collapse-btn");
  const signOutBtn = h("button", { type: "button", class: "nav-item as-button", title: "Sign out", onClick: signOut },
    icon("logout"), h("span", { text: "Sign out" }));

  const sidebar = h("aside", { class: "sidebar", id: "sidebar" },
    h("div", { class: "brand" }, h("span", { class: "brand-mark" }, icon("activity", { size: 18 })),
      h("span", {}, "Pulse", h("em", { text: "Ops" }))),
    nav,
    h("div", { class: "sidebar-foot" },
      h("a", { class: "me", href: "#/account", title: "Your account" },
        h("span", { class: "avatar", text: ctx.me.username[0] }),
        h("span", { class: "who" }, h("b", { text: ctx.me.username }), h("small", { text: ctx.me.role }))),
      signOutBtn, collapseBtn));

  ui.live = h("span", { class: "live", role: "status" }, h("span", { class: "pulse" }), h("span", { class: "label" }));
  ui.pause = button({ iconName: "pause", kind: "ghost", size: "sm", title: "Pause live updates", onClick: () => live.setPaused(!live.paused) });
  ui.range = chipGroup({ label: "Time range", value: live.range, options: RANGES, onChange: (v) => live.setRange(v) });
  const themeBtn = button({ iconName: themeIcon(), kind: "ghost", size: "sm", title: "Switch light or dark theme", onClick: toggleTheme });
  ui.themeBtn = themeBtn;
  const menuBtn = button({ iconName: "menu", kind: "ghost", size: "sm", title: "Open menu",
    onClick: () => ui.shell.classList.toggle("nav-open") });
  menuBtn.classList.add("menu-btn");
  const searchBtn = h("button", { type: "button", class: "btn search-trigger", onClick: openPalette, "aria-label": "Search and jump to" },
    icon("search", { size: 16 }), h("span", { text: "Search or jump to…" }), h("kbd", { text: navigator.platform.includes("Mac") ? "⌘K" : "Ctrl K" }));

  const topbar = h("header", { class: "topbar" }, menuBtn, searchBtn, h("div", { class: "spacer" }), ui.range, ui.live, ui.pause, themeBtn);
  ui.page = h("div", { class: "page", id: "content" });
  const main = h("main", { class: "main", id: "main", tabindex: "-1" }, topbar, ui.page);
  ui.shell.replaceChildren(h("a", { class: "skip-link", href: "#content", text: "Skip to content" }), sidebar, main);

  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openPalette();
    }
  });
  main.addEventListener("click", () => ui.shell.classList.remove("nav-open"));
}

function route() {
  const [path, query] = (window.location.hash.slice(1) || "/overview").split("?");
  const view = VIEWS.find((v) => v.path === path) || overview;
  current?.handle.destroy?.();
  ui.shell.classList.remove("nav-open");
  for (const [p, link] of ui.links) {
    if (p === view.path) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  ui.range.hidden = !view.usesRange;

  const heading = h("h1", { text: view.title, tabindex: "-1" });
  ui.page.replaceChildren(h("div", { class: "page-head" }, h("div", {}, heading, h("p", { class: "sub", text: view.subtitle }))));
  const params = new URLSearchParams(query || "");
  const handle = view.mount(ui.page, { ...ctx, params, setParams: (p) => setParams(view.path, p) }) || {};
  current = { view, handle };
  document.title = `${view.title} · PulseOps`;
  heading.focus({ preventScroll: true });
  handle.reload?.().catch((err) => toast(err.message, "error"));
  updateBadges();
  renderLiveStatus();
}

// Keeps filters in the URL (shareable, survives reload) without re-rendering the page.
function setParams(path, params) {
  const clean = Object.fromEntries(Object.entries(params).filter(([, v]) => v));
  const query = new URLSearchParams(clean).toString();
  history.replaceState(null, "", `#${path}${query ? `?${query}` : ""}`);
}

function updateBadges() {
  const open = live.incidents;
  const critical = open.some((i) => i.severity === "critical");
  ui.count.hidden = ui.dot.hidden = !open.length;
  ui.count.textContent = String(open.length);
  ui.count.className = critical ? "count" : "count warning";
  ui.links.get(incidents.path).setAttribute("aria-label", `Incidents, ${open.length} open`);
  document.title = `${open.length ? `(${open.length}) ` : ""}${current?.view.title || "PulseOps"} · PulseOps`;
}

function renderLiveStatus() {
  const status = live.status;
  const text = { live: "Live", paused: "Paused", stale: "No new data", offline: "Reconnecting…", connecting: "Connecting…" }[status];
  const ago = live.lastUpdate ? ` · ${Math.round((Date.now() - live.lastUpdate) / 1000)}s ago` : "";
  ui.live.className = `live ${status === "live" ? "live-on" : status}`;
  ui.live.lastChild.textContent = status === "live" ? text : `${text}${status === "stale" ? ago : ""}`;
  ui.pause.replaceChildren(icon(live.paused ? "play" : "pause", { size: 16 }));
  ui.pause.title = live.paused ? "Resume live updates" : "Pause live updates";
  ui.pause.setAttribute("aria-label", ui.pause.title);
}

function toggleNav() {
  const collapsed = ui.shell.classList.toggle("collapsed");
  localStorage.setItem("pulseops.nav", collapsed ? "collapsed" : "open");
  setTimeout(() => current?.handle.update?.(), 50); // charts resize with the content area
}

function themeIcon() {
  return document.documentElement.dataset.theme === "light" ? "moon" : "sun";
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("pulseops.theme", next);
  ui.themeBtn.replaceChildren(icon(themeIcon(), { size: 16 }));
  current?.handle.update?.();
}

async function signOut() {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } finally {
    window.location.assign("/login");
  }
}

// Command palette: jump to a page, an open incident, an API route or an app.

function paletteItems() {
  const items = VIEWS.filter((v) => !v.adminOnly || ctx.me.role === "admin")
    .map((v) => ({ group: "Pages", label: v.title, iconName: v.iconName, href: `#${v.path}`, kind: "Page" }));
  for (const inc of live.incidents) {
    items.push({ group: "Open incidents", label: inc.title, iconName: "alert", kind: inc.severity,
      href: `#/incidents?status=open&q=${encodeURIComponent(inc.title)}` });
  }
  for (const name of Object.keys(live.latest).filter((n) => n.startsWith("api.route_p95_ms:"))) {
    const routeName = name.split(":").slice(1).join(":");
    items.push({ group: "API routes", label: routeName, iconName: "zap", kind: "Route",
      href: `#/api?q=${encodeURIComponent(routeName)}` });
  }
  return items;
}

const appItem = (a) => ({ group: "Apps", label: a.app, iconName: "apps", kind: a.growing ? "Growing" : "App",
  href: `#/apps?q=${encodeURIComponent(a.app)}` });

const ACTIONS = [
  { group: "Actions", label: "Switch light or dark theme", iconName: "sun", kind: "Action", run: toggleTheme },
  { group: "Actions", label: "Sign out", iconName: "logout", kind: "Action", run: signOut },
];

function openPalette() {
  const base = paletteItems();
  let all = [...base, ...(live.apps?.items || []).map(appItem), ...ACTIONS];
  const list = h("ul", { role: "listbox", id: "palette-list", "aria-label": "Results" });
  let matches = all;
  let active = 0;
  const search = searchBox({ placeholder: "Type a page, incident, route or app…", delay: 0, onInput: filter });
  search.input.setAttribute("aria-controls", "palette-list");
  const dialog = modal({ title: "Search", body: h("div", {}, search.el, list), wide: true });
  dialog.box.classList.add("palette");
  search.input.focus();
  // Every app, not just the few on the live stream. Added when it arrives; the list stays usable meanwhile.
  api("/api/apps?limit=200").then((data) => {
    all = [...base, ...data.items.map(appItem), ...ACTIONS];
    if (list.isConnected) filter(search.input.value.trim());
  }).catch(() => {});

  function filter(q) {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    matches = all.filter((item) => words.every((w) => `${item.label} ${item.group}`.toLowerCase().includes(w)));
    active = 0;
    render();
  }
  function render() {
    let group = "";
    const rows = [];
    matches.forEach((item, i) => {
      if (item.group !== group) {
        group = item.group;
        rows.push(h("li", { class: "group", role: "presentation", text: group }));
      }
      const row = h("li", { role: "option", id: `opt-${i}`, "aria-selected": String(i === active) },
        icon(item.iconName, { size: 16 }), h("span", { text: item.label }), h("span", { class: "kind", text: item.kind }));
      row.addEventListener("click", () => choose(item));
      rows.push(row);
    });
    if (!matches.length) rows.push(h("li", { class: "group", text: "No matches" }));
    list.replaceChildren(...rows);
    search.input.setAttribute("aria-activedescendant", matches.length ? `opt-${active}` : "");
    list.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }
  function choose(item) {
    dialog.close();
    if (item.run) item.run();
    else window.location.hash = item.href;
  }
  search.input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      active = (active + (e.key === "ArrowDown" ? 1 : -1) + matches.length) % Math.max(matches.length, 1);
      render();
    } else if (e.key === "Enter" && matches[active]) {
      e.preventDefault();
      choose(matches[active]);
    }
  });
  render();
}

boot().catch((err) => {
  document.getElementById("app").replaceChildren(h("div", { class: "empty" },
    h("h3", { text: "PulseOps couldn't start" }), h("p", { text: err.message })));
});
