// Canvas time-series charts: a full line chart with legend + tooltip, and a tiny sparkline.
import { clockTime, formatValue, h } from "./dom.js";

const PALETTE = ["--accent", "--violet", "--warn", "--teal", "--ok"];
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

function prepare(canvas) {
  const w = canvas.clientWidth;
  const ht = canvas.clientHeight;
  if (!w || !ht) return null;
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(ht * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(ht * dpr);
  }
  const g = canvas.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, ht);
  return { g, w, h: ht };
}

// Rounds an axis maximum up to 1, 2, 2.5 or 5 times a power of ten.
function niceMax(value) {
  if (value <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(value));
  return [1, 2, 2.5, 5, 10].map((m) => m * p).find((m) => m >= value);
}

export function drawSparkline(canvas, points, colorVar = "--accent") {
  const c = prepare(canvas);
  if (!c || points.length < 2) return;
  const { g, w, h: ht } = c;
  const values = points.map((p) => p[1]);
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const span = hi - lo || 1;
  const t0 = points[0][0];
  const tSpan = points[points.length - 1][0] - t0 || 1;
  const X = (t) => ((t - t0) / tSpan) * (w - 2) + 1;
  const Y = (v) => ht - 3 - ((v - lo) / span) * (ht - 6);
  const color = cssVar(colorVar);
  g.beginPath();
  points.forEach(([t, v], i) => (i ? g.lineTo(X(t), Y(v)) : g.moveTo(X(t), Y(v))));
  g.strokeStyle = color;
  g.lineWidth = 1.5;
  g.stroke();
  g.lineTo(X(points[points.length - 1][0]), ht);
  g.lineTo(X(t0), ht);
  g.closePath();
  g.globalAlpha = 0.12;
  g.fillStyle = color;
  g.fill();
  g.globalAlpha = 1;
}

export class LineChart {
  /**
   * series: [{ metric, label, color? }]; unit: "%", "ms"...; max: fixed y max (e.g. 100);
   * threshold: draws the alert limit as a dashed line.
   */
  constructor({ series, unit = "", max = null, threshold = null, tall = false, label = "Chart" }) {
    this.series = series.map((s, i) => ({ ...s, color: s.color || PALETTE[i % PALETTE.length], visible: true }));
    this.unit = unit;
    this.max = max;
    this.threshold = threshold;
    this.range = 3600;
    this.data = {};
    this.cursor = null; // timestamp under the pointer or keyboard focus

    this.legend = h("div", { class: "legend" });
    this.canvas = h("canvas", { role: "img", "aria-label": label, tabindex: "0" });
    this.emptyNote = h("div", { class: "empty-chart", text: "Waiting for data…" });
    this.tip = h("div", { class: "tooltip", hidden: true });
    this.el = h("div", { class: tall ? "chart tall" : "chart" }, this.legend, this.canvas, this.emptyNote, this.tip);
    this.label = label;
    this.buildLegend();

    this.canvas.addEventListener("pointermove", (e) => this.pointAt(e.offsetX));
    this.canvas.addEventListener("pointerleave", () => this.setCursor(null));
    this.canvas.addEventListener("blur", () => this.setCursor(null));
    this.canvas.addEventListener("keydown", (e) => this.onKey(e));
    new ResizeObserver(() => this.draw()).observe(this.canvas);
  }

  buildLegend() {
    this.legendItems = this.series.map((s) => {
      const value = h("b");
      const btn = h("button", { type: "button", "aria-pressed": "true", title: `Show or hide ${s.label}` },
        h("span", { class: "swatch" }), s.label, value);
      btn.firstChild.style.background = `var(${s.color})`;
      btn.addEventListener("click", () => {
        s.visible = !s.visible;
        btn.setAttribute("aria-pressed", String(s.visible));
        this.draw();
      });
      this.legend.append(btn);
      return { s, value };
    });
  }

  setRange(seconds) {
    this.range = seconds;
    this.draw();
  }

  setData(seriesByMetric) {
    for (const s of this.series) this.data[s.metric] = seriesByMetric[s.metric] || [];
    this.draw();
  }

  get metrics() {
    return this.series.map((s) => s.metric);
  }

  visiblePoints(s, from) {
    return (this.data[s.metric] || []).filter((p) => p[0] >= from);
  }

  fmt(v) {
    return `${formatValue(v, this.unit)}${this.unit}`;
  }

  draw() {
    const c = prepare(this.canvas);
    if (!c) return;
    const { g, w, h: ht } = c;
    const padL = 44, padR = 12, padT = 8, padB = 22;
    const pw = w - padL - padR;
    const ph = ht - padT - padB;
    const x1 = Date.now() / 1000;
    const x0 = x1 - this.range;
    const shown = this.series.filter((s) => s.visible).map((s) => ({ s, pts: this.visiblePoints(s, x0) }));
    const all = shown.flatMap((d) => d.pts.map((p) => p[1]));
    this.emptyNote.hidden = all.length > 0;

    for (const item of this.legendItems) {
      const pts = this.data[item.s.metric] || [];
      item.value.textContent = pts.length ? this.fmt(pts[pts.length - 1][1]) : "–";
    }
    const latest = this.legendItems.map((i) => `${i.s.label} ${i.value.textContent}`).join(", ");
    this.canvas.setAttribute("aria-label", `${this.label}. Latest: ${latest}. Use arrow keys to read values.`);

    const top = this.max ?? niceMax(Math.max(...all, this.threshold ?? 0, 0) * 1.15);
    const X = (t) => padL + ((t - x0) / this.range) * pw;
    const Y = (v) => padT + ph - (Math.min(v, top) / top) * ph;
    this.geometry = { padL, pw, x0 };

    // Grid and axes
    g.font = "11px " + cssVar("--font");
    g.fillStyle = cssVar("--text-faint");
    g.strokeStyle = cssVar("--border");
    g.lineWidth = 1;
    g.textAlign = "right";
    for (let i = 0; i <= 4; i++) {
      const v = (top * i) / 4;
      const y = Math.round(Y(v)) + 0.5;
      g.beginPath();
      g.moveTo(padL, y);
      g.lineTo(w - padR, y);
      g.stroke();
      g.fillText(formatValue(v, this.unit, v >= 10 || v === 0 ? 0 : 1), padL - 6, y + 3.5);
    }
    const ticks = w < 420 ? 3 : 5;
    for (let i = 0; i < ticks; i++) {
      const t = x0 + (this.range * (i + 0.5)) / ticks;
      g.textAlign = "center";
      g.fillText(clockTime(t, this.range > 86400 / 2), X(t), ht - 5);
    }

    if (this.threshold != null) {
      g.save();
      g.setLineDash([5, 4]);
      g.strokeStyle = cssVar("--crit");
      g.globalAlpha = 0.75;
      const y = Math.round(Y(this.threshold)) + 0.5;
      g.beginPath();
      g.moveTo(padL, y);
      g.lineTo(w - padR, y);
      g.stroke();
      g.setLineDash([]);
      g.fillStyle = cssVar("--crit");
      g.textAlign = "right";
      g.fillText(`limit ${this.fmt(this.threshold)}`, w - padR, y - 4);
      g.restore();
    }

    // A gap in the data (collector stopped) breaks the line instead of drawing a false slope.
    const gap = Math.max(30, this.range / 40);
    shown.forEach(({ s, pts }, index) => {
      if (pts.length < 2) return;
      const color = cssVar(s.color);
      g.beginPath();
      pts.forEach(([t, v], i) => {
        if (i && t - pts[i - 1][0] > gap) g.moveTo(X(t), Y(v));
        else if (i) g.lineTo(X(t), Y(v));
        else g.moveTo(X(t), Y(v));
      });
      g.strokeStyle = color;
      g.lineWidth = 1.7;
      g.stroke();
      if (index === 0) {
        const grad = g.createLinearGradient(0, padT, 0, padT + ph);
        grad.addColorStop(0, color);
        grad.addColorStop(1, "transparent");
        g.lineTo(X(pts[pts.length - 1][0]), Y(0));
        g.lineTo(X(pts[0][0]), Y(0));
        g.closePath();
        g.globalAlpha = 0.14;
        g.fillStyle = grad;
        g.fill();
        g.globalAlpha = 1;
      }
    });

    this.drawCursor(g, shown, X, Y, padT, ph, w);
  }

  drawCursor(g, shown, X, Y, padT, ph, w) {
    if (this.cursor == null || !shown.some((d) => d.pts.length)) {
      this.tip.hidden = true;
      return;
    }
    const x = X(this.cursor);
    g.strokeStyle = cssVar("--border-strong");
    g.beginPath();
    g.moveTo(x, padT);
    g.lineTo(x, padT + ph);
    g.stroke();

    const rows = [];
    let shownTs = this.cursor;
    for (const { s, pts } of shown) {
      if (!pts.length) continue;
      const p = nearest(pts, this.cursor);
      shownTs = p[0];
      g.fillStyle = cssVar(s.color);
      g.beginPath();
      g.arc(X(p[0]), Y(p[1]), 3.5, 0, Math.PI * 2);
      g.fill();
      const swatch = h("span", { class: "swatch" });
      swatch.style.background = `var(${s.color})`;
      rows.push(h("div", { class: "row" }, swatch, s.label, h("b", { text: this.fmt(p[1]) })));
    }
    this.tip.replaceChildren(h("div", { class: "t", text: new Date(shownTs * 1000).toLocaleTimeString() }), ...rows);
    this.tip.hidden = false;
    const tipW = this.tip.offsetWidth;
    const left = x + 14 + tipW > w ? x - 14 - tipW : x + 14;
    this.tip.style.left = `${Math.max(0, left)}px`;
    this.tip.style.top = "28px";
  }

  pointAt(offsetX) {
    if (!this.geometry) return;
    const { padL, pw, x0 } = this.geometry;
    const t = x0 + ((offsetX - padL) / pw) * this.range;
    this.setCursor(Math.min(Math.max(t, x0), x0 + this.range));
  }

  setCursor(t) {
    this.cursor = t;
    this.draw();
  }

  // Keyboard access to values: arrows step through time, Home/End jump to the ends.
  onKey(e) {
    const step = this.range / 60;
    const now = Date.now() / 1000;
    const start = this.cursor ?? now;
    const moves = { ArrowLeft: start - step, ArrowRight: start + step, Home: now - this.range, End: now };
    if (!(e.key in moves)) return;
    e.preventDefault();
    this.setCursor(Math.min(Math.max(moves[e.key], now - this.range), now));
  }
}

function nearest(points, t) {
  let lo = 0;
  let hi = points.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (points[mid][0] < t) lo = mid + 1;
    else hi = mid;
  }
  if (lo > 0 && Math.abs(points[lo - 1][0] - t) < Math.abs(points[lo][0] - t)) lo -= 1;
  return points[lo];
}
