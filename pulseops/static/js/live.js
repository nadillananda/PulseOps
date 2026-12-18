// Live data: one server-sent-event stream shared by every page, plus a cache of chart history.
import { api } from "./api.js";

const STALE_AFTER_MS = 20_000;

class Live extends EventTarget {
  constructor() {
    super();
    this.latest = {};
    this.incidents = [];
    this.apps = null; // { ts, items }: biggest apps and any growing one
    this.lastUpdate = 0;
    this.paused = false;
    this.connected = false;
    this.range = Number(localStorage.getItem("pulseops.range")) || 3600;
    this.history = new Map(); // metric -> [[ts, value], ...] for the current range
  }

  start() {
    const source = new EventSource("/api/stream");
    source.onopen = () => {
      this.connected = true;
      this.emit("status");
    };
    source.onerror = () => {
      this.connected = false;
      this.emit("status");
    };
    source.addEventListener("signed-out", () => window.location.assign("/login"));
    source.onmessage = (event) => this.receive(JSON.parse(event.data));
    setInterval(() => this.emit("status"), 5000);
  }

  receive({ metrics, incidents, apps_top: apps }) {
    this.incidents = incidents;
    this.lastUpdate = Date.now();
    if (this.paused) {
      this.emit("status");
      return;
    }
    this.latest = metrics;
    this.apps = apps || null;
    for (const [name, { ts, value }] of Object.entries(metrics)) {
      const points = this.history.get(name);
      if (points && (!points.length || ts > points[points.length - 1][0])) {
        points.push([ts, value]);
        while (points.length && points[0][0] < ts - this.range - 60) points.shift();
      }
    }
    this.emit("update");
    this.emit("status");
  }

  /** Ensure history for these metrics is loaded for the current range. */
  async load(metrics) {
    const missing = [...new Set(metrics)].filter((m) => !this.history.has(m));
    for (let i = 0; i < missing.length; i += 24) {
      const chunk = missing.slice(i, i + 24);
      const query = new URLSearchParams(chunk.map((m) => ["name", m]));
      query.set("minutes", String(this.range / 60));
      const data = await api(`/api/metrics/series?${query}`);
      for (const m of chunk) this.history.set(m, data[m] || []);
    }
    return Object.fromEntries(metrics.map((m) => [m, this.history.get(m) || []]));
  }

  setRange(seconds) {
    this.range = seconds;
    localStorage.setItem("pulseops.range", String(seconds));
    this.history.clear();
    this.emit("range");
  }

  setPaused(paused) {
    this.paused = paused;
    if (!paused) {
      this.history.clear(); // reload so charts catch up on what was missed
      this.emit("range");
    }
    this.emit("status");
  }

  /** "live" | "paused" | "stale" | "offline" | "connecting" */
  get status() {
    if (this.paused) return "paused";
    if (!this.lastUpdate) return this.connected ? "connecting" : "offline";
    if (Date.now() - this.lastUpdate > STALE_AFTER_MS) return this.connected ? "stale" : "offline";
    return "live";
  }

  async loadLatest() {
    this.latest = await api("/api/metrics/latest");
    return this.latest;
  }

  emit(type) {
    this.dispatchEvent(new Event(type));
  }
}

export const live = new Live();
