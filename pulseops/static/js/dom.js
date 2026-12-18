// DOM building and formatting helpers.
// Text always goes in through textContent, never innerHTML, so data can't inject markup.

/** h("button", { class: "btn", onClick }, "Save") -> <button class="btn">Save</button> */
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value == null || value === false) continue;
    if (key === "class") el.className = value;
    else if (key === "text") el.textContent = value;
    else if (key === "dataset") Object.assign(el.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") el.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === "value" || key === "checked") el[key] = value;
    else el.setAttribute(key, value === true ? "" : value);
  }
  append(el, children);
  return el;
}

export function append(parent, children) {
  for (const child of children.flat(Infinity)) {
    if (child == null || child === false) continue;
    parent.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return parent;
}

export function clear(el) {
  el.replaceChildren();
  return el;
}

export function debounce(fn, ms = 200) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

// Formatting

export function formatValue(value, unit = "", digits) {
  if (value == null || Number.isNaN(value)) return "–";
  const d = digits ?? (Math.abs(value) >= 100 || unit === "ms" ? 0 : Math.abs(value) >= 10 ? 1 : 2);
  return value.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
}

/** 820 -> "820 MB", 3174 -> "3.1 GB" */
export function formatMB(mb) {
  if (mb == null || Number.isNaN(mb)) return "–";
  return Math.abs(mb) >= 1024 ? `${formatValue(mb / 1024, "", 1)} GB` : `${formatValue(mb, "", 0)} MB`;
}

export function timeAgo(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 45) return "just now";
  if (s < 90 * 60) return `${Math.round(s / 60)} min ago`;
  if (s < 36 * 3600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export function duration(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 90) return `${s}s`;
  if (s < 90 * 60) return `${Math.round(s / 60)} min`;
  if (s < 36 * 3600) return `${(s / 3600).toFixed(1)} h`;
  return `${(s / 86400).toFixed(1)} d`;
}

export function clockTime(ts, withDate = false) {
  const opts = { hour: "2-digit", minute: "2-digit" };
  if (withDate) Object.assign(opts, { month: "short", day: "numeric" });
  return new Date(ts * 1000).toLocaleString(undefined, opts);
}
