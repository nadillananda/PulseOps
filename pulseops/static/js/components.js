// Shared UI pieces. Every page builds from these so search, filters and cards behave the same everywhere.
import { LineChart, drawSparkline } from "./chart.js";
import { debounce, formatValue, h } from "./dom.js";
import { icon } from "./icons.js";

export function button({ label, iconName, kind = "", size = "", title, onClick, type = "button", disabled }) {
  const classes = ["btn", kind, size, label ? "" : "icon-only"].filter(Boolean).join(" ");
  // Icon-only buttons get their accessible name from `title`.
  return h("button", { type, class: classes, title, "aria-label": label ? null : title, onClick, disabled },
    iconName && icon(iconName, { size: size === "sm" ? 16 : 18 }), label);
}

/** Shows a spinner in the button while `task` runs, so it can't be clicked twice. */
export async function withBusy(btn, task) {
  const original = [...btn.childNodes];
  btn.disabled = true;
  btn.replaceChildren(h("span", { class: "spinner", "aria-hidden": "true" }), ...original.filter((n) => n.nodeType === 3));
  try {
    return await task();
  } finally {
    btn.disabled = false;
    btn.replaceChildren(...original);
  }
}

export function searchBox({ placeholder = "Search", value = "", label, onInput, delay = 200 }) {
  const input = h("input", { class: "input", type: "search", placeholder, value, "aria-label": label || placeholder,
    autocomplete: "off", spellcheck: "false" });
  const clearBtn = button({ iconName: "x", kind: "ghost", size: "sm", title: "Clear search" });
  clearBtn.classList.add("clear");
  clearBtn.hidden = !value;
  const fire = debounce(() => onInput?.(input.value.trim()), delay);
  input.addEventListener("input", () => {
    clearBtn.hidden = !input.value;
    fire();
  });
  clearBtn.addEventListener("click", () => {
    input.value = "";
    clearBtn.hidden = true;
    onInput?.("");
    input.focus();
  });
  const el = h("div", { class: "search", role: "search" }, icon("search", { size: 16 }), input, clearBtn);
  return { el, input };
}

/** Single-choice chip group, used for filters, segmented tabs and the time range. */
export function chipGroup({ options, value, label, onChange }) {
  const el = h("div", { class: "chips", role: "group", "aria-label": label });
  const buttons = options.map((opt) => {
    const btn = h("button", { type: "button", class: "chip", "aria-pressed": String(opt.value === value) },
      opt.swatch && h("span", { class: "swatch" }), opt.label, opt.count != null && h("span", { class: "n", text: opt.count }));
    if (opt.swatch) btn.firstChild.style.background = `var(${opt.swatch})`;
    btn.addEventListener("click", () => {
      if (opt.value === value) return;
      value = opt.value;
      buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(options[i].value === value)));
      onChange(value);
    });
    el.append(btn);
    return btn;
  });
  return el;
}

export function card({ title, iconName, meta, body, className = "" }) {
  return h("section", { class: `card ${className}`.trim() },
    title && h("div", { class: "card-head" }, h("h2", {}, iconName && icon(iconName, { size: 16 }), title),
      meta && h("div", { class: "meta" }, meta)),
    h("div", { class: "card-body" }, body));
}

export function badge(kind, text) {
  return h("span", { class: `badge ${kind}` }, text ?? kind);
}

export function emptyState({ iconName = "inbox", title, body, code }) {
  return h("div", { class: "empty" },
    h("div", { class: "ring" }, icon(iconName, { size: 24 })),
    h("h3", { text: title }),
    body && h("p", { text: body }),
    code && codeBlock(code));
}

export function codeBlock(text) {
  const copy = button({ iconName: "copy", kind: "ghost", size: "sm", title: "Copy" });
  copy.addEventListener("click", async () => {
    await navigator.clipboard?.writeText(text);
    toast("Copied to clipboard");
  });
  return h("div", { class: "codeblock" }, h("code", { text }), copy);
}

/**
 * KPI tile with a sparkline. Turns amber/red as the value nears the alert threshold.
 * spec: { metric, label, iconName, unit, digits, threshold, note(latest), level(value, latest) -> "", "warning", "critical" }
 */
export function statTile(spec) {
  const value = h("div", { class: "value num" }, "–");
  const note = h("div", { class: "note" });
  const spark = h("canvas", { "aria-hidden": "true" });
  const el = h("div", { class: "card tile", hidden: true },
    h("div", { class: "label" }, icon(spec.iconName || "activity", { size: 15 }), spec.label), value, note, spec.spark !== false && spark);
  function update(latest, points = []) {
    const m = latest[spec.metric];
    if (!m) return;
    el.hidden = false;
    const display = spec.format ? spec.format(m.value, latest) : formatValue(m.value, spec.unit, spec.digits);
    value.replaceChildren(display, spec.unit ? h("small", { text: spec.unit }) : "");
    const level = spec.level ? spec.level(m.value, latest)
      : spec.threshold == null ? "" : m.value >= spec.threshold ? "critical" : m.value >= spec.threshold * 0.85 ? "warning" : "";
    el.classList.toggle("warning", level === "warning");
    el.classList.toggle("critical", level === "critical");
    note.textContent = spec.note ? spec.note(m.value, latest) : level ? `Limit ${spec.threshold}${spec.unit || ""}` : "";
    if (spec.spark !== false) drawSparkline(spark, points.slice(-120), level === "critical" ? "--crit" : level ? "--warn" : "--accent");
  }
  return { el, update, metric: spec.metric };
}

/** A card holding a LineChart; `chart` is exposed so pages can feed it data. */
export function chartCard({ title, iconName, wide = false, ...chartOptions }) {
  const chart = new LineChart({ label: title, ...chartOptions });
  const csv = downloadButton(`Download ${title} data (CSV)`, () => {
    const query = new URLSearchParams(chart.metrics.map((m) => ["name", m]));
    query.set("minutes", String(Math.round(chart.range / 60)));
    query.set("label", title);
    return `/api/metrics/export?${query}`;
  });
  const el = card({ title, iconName, meta: csv, body: chart.el, className: wide ? "wide" : "" });
  return { el, chart };
}

/** Icon button that downloads the file at url(); the URL is built on click so it follows the filters. */
export function downloadButton(title, url, label) {
  return button({ label, iconName: "download", kind: "ghost", size: "sm", title, onClick: () => {
    const link = h("a", { href: url(), download: "" });
    document.body.append(link);
    link.click();
    link.remove();
  } });
}

/**
 * Sortable table. columns: [{ key, label, align, sortable, render(row) }]
 * onSort(key, dir) hears header clicks; pinned rows stay at the bottom whatever the sort.
 */
export function dataTable({ columns, rows = [], sortKey, sortDir = "desc", empty, onSort }) {
  let pinned = [];
  const tbody = h("tbody");
  const headers = columns.map((col) => {
    const th = h("th", { scope: "col", class: col.align === "right" ? "right" : "" });
    if (col.sortable) {
      th.setAttribute("aria-sort", "none");
      th.append(h("button", { type: "button", onClick: () => sortBy(col.key) }, col.label));
    } else th.append(col.label || "");
    return th;
  });
  const table = h("table", {}, h("thead", {}, h("tr", {}, headers)), tbody);
  const emptyRow = () => h("tr", {}, h("td", { colspan: columns.length }, empty || "Nothing to show."));

  function sortBy(key) {
    sortDir = key === sortKey && sortDir === "desc" ? "asc" : "desc";
    sortKey = key;
    render();
    onSort?.(sortKey, sortDir);
  }

  const rowEl = (row, className) => h("tr", { class: className }, columns.map((col) =>
    h("td", { class: col.align === "right" ? "right num" : "" }, col.render ? col.render(row) : row[col.key])));

  function render() {
    headers.forEach((th, i) => {
      if (columns[i].sortable) th.setAttribute("aria-sort", columns[i].key !== sortKey ? "none" : sortDir === "asc" ? "ascending" : "descending");
    });
    const sorted = sortKey ? [...rows].sort((a, b) => compare(a[sortKey], b[sortKey]) * (sortDir === "asc" ? 1 : -1)) : rows;
    tbody.replaceChildren(...(sorted.length ? sorted.map((row) => rowEl(row)) : [emptyRow()]),
      ...pinned.map((row) => rowEl(row, "pinned")));
  }

  render();
  return {
    el: h("div", { class: "table-wrap" }, table),
    setRows(next, nextPinned = []) {
      rows = next;
      pinned = nextPinned;
      render();
    },
    setSort(key, dir = "desc") {
      sortKey = key;
      sortDir = dir;
      render();
    },
  };
}

function compare(a, b) {
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a ?? "").localeCompare(String(b ?? ""));
}

export function toggleSwitch({ checked, label, onChange, disabled }) {
  const input = h("input", { type: "checkbox", role: "switch", checked, disabled, "aria-label": label });
  input.addEventListener("change", () => onChange(input.checked, input));
  return h("label", { class: "switch" }, input, h("span", { class: "track" }));
}

/** Labelled input with helper text and an inline error that screen readers announce. */
export function field({ label, input, hint, id }) {
  input.id = id;
  const error = h("div", { class: "error", id: `${id}-error`, role: "alert", hidden: true });
  const hintEl = hint && h("div", { class: "hint", id: `${id}-hint`, text: hint });
  input.setAttribute("aria-describedby", [hint && `${id}-hint`, `${id}-error`].filter(Boolean).join(" "));
  const el = h("div", { class: "field" }, h("label", { for: id, text: label }), input.closest?.(".input-wrap") || input, hintEl, error);
  return {
    el,
    input,
    setError(message) {
      error.textContent = message || "";
      error.hidden = !message;
      input.setAttribute("aria-invalid", String(Boolean(message)));
    },
  };
}

/** Password input with a show/hide toggle. Paste and password managers keep working. */
export function passwordInput({ autocomplete = "current-password", name }) {
  const input = h("input", { class: "input", type: "password", autocomplete, name, required: true, maxlength: "256" });
  const toggle = button({ iconName: "eye", kind: "ghost", size: "sm", title: "Show password" });
  toggle.addEventListener("click", () => {
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    toggle.replaceChildren(icon(show ? "eyeOff" : "eye", { size: 16 }));
    toggle.setAttribute("aria-label", show ? "Hide password" : "Show password");
  });
  h("div", { class: "input-wrap" }, input, toggle);
  return input;
}

/** Rough strength score 0-4 from length and character variety, for the meter only. */
export function passwordStrength(pw) {
  if (pw.length < 12) return pw ? 1 : 0;
  const kinds = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(pw)).length;
  return Math.min(4, 2 + (pw.length >= 16) + (kinds >= 3));
}

// Modal dialogs

let openModal = null;

export function modal({ title, body, actions = [], wide = false, onClose }) {
  const previous = document.activeElement;
  const closeBtn = button({ iconName: "x", kind: "ghost", size: "sm", title: "Close" });
  const titleId = `modal-${Math.random().toString(36).slice(2)}`;
  const box = h("div", { class: wide ? "modal wide" : "modal", role: "dialog", "aria-modal": "true", "aria-labelledby": titleId },
    h("div", { class: "modal-head" }, h("h2", { id: titleId, text: title }), closeBtn),
    h("div", { class: "modal-body" }, body),
    actions.length ? h("div", { class: "modal-foot" }, actions) : null);
  const overlay = h("div", { class: "overlay" }, box);

  function close() {
    overlay.remove();
    document.removeEventListener("keydown", onKey, true);
    openModal = null;
    previous?.focus?.();
    onClose?.();
  }
  function onKey(e) {
    if (e.key === "Escape") {
      e.stopPropagation();
      close();
    } else if (e.key === "Tab") trapFocus(e, box);
  }
  closeBtn.addEventListener("click", close);
  overlay.addEventListener("mousedown", (e) => e.target === overlay && close());
  document.addEventListener("keydown", onKey, true);
  openModal?.close();
  document.body.append(overlay);
  openModal = { close };
  (box.querySelector("input, select, textarea, .btn.primary") || closeBtn).focus();
  return { close, box };
}

function trapFocus(e, root) {
  const items = [...root.querySelectorAll("button, input, select, textarea, a[href], [tabindex='0']")].filter((el) => !el.disabled && el.offsetParent);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (e.shiftKey && document.activeElement === first) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault();
    first.focus();
  }
}

export function confirmDialog({ title, message, confirmLabel = "Confirm", danger = false }) {
  return new Promise((resolve) => {
    let answered = false;
    const ok = button({ label: confirmLabel, kind: danger ? "danger solid" : "primary" });
    const cancel = button({ label: "Cancel" });
    const m = modal({ title, body: h("p", { class: "muted", text: message }), actions: [cancel, ok],
      onClose: () => !answered && resolve(false) });
    ok.addEventListener("click", () => {
      answered = true;
      m.close();
      resolve(true);
    });
    cancel.addEventListener("click", () => m.close());
    ok.focus();
  });
}

// Toasts

let toastRegion = null;

export function toast(message, kind = "ok") {
  if (!toastRegion) {
    toastRegion = h("div", { class: "toasts", role: "status", "aria-live": "polite" });
    document.body.append(toastRegion);
  }
  const el = h("div", { class: `toast ${kind}` }, icon(kind === "error" ? "alert" : "checkCircle"), h("span", { text: message }));
  toastRegion.append(el);
  setTimeout(() => el.remove(), kind === "error" ? 6000 : 3500);
}
