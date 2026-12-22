import { api } from "../api.js";
import { badge, button, card, codeBlock, dataTable, emptyState, searchBox, toast, toggleSwitch, withBusy } from "../components.js";
import { clockTime, formatValue, h } from "../dom.js";
import { SOURCE_LABELS } from "./common.js";

const CHANNELS = {
  webhook: { label: "Webhook", env: "PULSEOPS_NOTIFY_WEBHOOK=https://example.com/hooks/pulseops" },
  slack: { label: "Slack", env: "PULSEOPS_NOTIFY_SLACK=https://hooks.slack.com/services/…" },
  email: { label: "Email", env: "PULSEOPS_SMTP_URL=smtps://user:<password>@smtp.example.com:465" },
};
const EVENT_LABELS = { opened: "opened", escalated: "became critical", resolved: "resolved", test: "test" };

export default {
  path: "/settings",
  title: "Settings",
  subtitle: "When incidents open, and where alerts go.",
  iconName: "bell",
  adminOnly: true,

  mount(root, { me, thresholds }) {
    if (me.role !== "admin") {
      root.append(emptyState({ iconName: "lock", title: "Admins only", body: "Ask an admin to change settings." }));
      return {};
    }
    const rules = h("div");
    const holder = h("div", { class: "stack" });
    root.append(h("div", { class: "stack" }, rules, holder));
    api("/api/rules").then((list) => rules.replaceChildren(rulesCard(list, thresholds)));
    const load = async () => holder.replaceChildren(notificationsCard(await api("/api/notifications"), load));
    load();
    return {};
  },
};

// Alert rules: the limit, how far ahead to warn, and on/off. Saved as soon as a value changes.

const AHEAD_MINUTES = [5, 10, 15, 30, 60, 120, 360, 720, 1440, 4320, 10080];

/** 30 -> "30 min", 120 -> "2 h", 1440 -> "1 day" */
function aheadLabel(minutes) {
  if (minutes < 60) return `${minutes} min`;
  if (minutes < 1440) return `${+(minutes / 60).toFixed(1)} h`;
  const days = +(minutes / 1440).toFixed(1);
  return `${days} day${days === 1 ? "" : "s"}`;
}

function rulesCard(list, thresholds) {
  let query = "";
  const rows = new Map(list.map((r) => [r.kind, r]));
  const table = dataTable({
    sortKey: "title",
    sortDir: "asc",
    empty: "No rules match.",
    columns: [
      { key: "title", label: "Rule", sortable: true, render: (r) => h("div", { class: "rule-cell" },
        h("b", { text: r.title }), h("span", { class: "tag", text: SOURCE_LABELS[r.source] || r.source })) },
      { key: "threshold", label: "Limit", render: limitCell },
      { key: "horizon_s", label: "Warn ahead", render: aheadCell },
      { key: "enabled", label: "On", render: (r) => toggleSwitch({ checked: r.enabled, label: `${r.title} on`,
        onChange: (on, input) => save(r, { enabled: on }, () => (input.checked = !on)) }) },
      { key: "changed_by", label: "", align: "right", render: (r) => (r.changed_by
        ? h("div", { class: "rule-changed" }, h("span", { class: "faint", text: `Changed by ${r.changed_by}` }),
          button({ label: "Reset", size: "sm", kind: "ghost", title: `Reset ${r.title} to its defaults`, onClick: () => reset(r) }))
        : "") },
    ],
  });
  const search = searchBox({ placeholder: "Search rules", onInput: (q) => { query = q.toLowerCase(); render(); } });
  const el = card({ title: "Alert rules", iconName: "alert", meta: "Saved as soon as you change a value",
    body: h("div", { class: "toolbar card-toolbar" }, search.el), className: "flush" });
  el.append(table.el, h("p", { class: "card-note faint", text: "\u201cWarn ahead\u201d is how far into the future a "
    + "rising trend may cross the limit and still raise an incident. A switched-off rule closes its open incident "
    + "after a minute." }));

  function limitCell(r) {
    if (!r.limits) return h("span", { class: "faint", text: r.anomaly ? "Jumps far above its usual level" : "Fixed" });
    // A plain number, never a locale-formatted one: "1.000" would be read as 1 in a field like this.
    const input = h("input", { class: "input compact num", type: "number", min: r.limits[0], max: r.limits[1],
      step: r.unit === "checks" ? 1 : "any", value: String(Math.round(r.threshold * 10) / 10),
      "aria-label": `${r.title} limit` });
    input.addEventListener("change", () => {
      const value = Number(input.value);
      if (!Number.isFinite(value) || value < r.limits[0] || value > r.limits[1]) {
        toast(`${r.title}: use a value from ${r.limits[0]} to ${r.limits[1]}`, "error");
        input.value = String(r.threshold);
        return;
      }
      save(r, { threshold: value }, () => (input.value = String(r.threshold)));
    });
    const changed = r.default_threshold != null && r.threshold !== r.default_threshold;
    return h("div", { class: "limit-cell" }, input, h("span", { class: "faint", text: r.unit }),
      changed && h("span", { class: "faint", text: `default ${formatValue(r.default_threshold, "", r.unit === "%" ? 0 : undefined)}` }));
  }

  function aheadCell(r) {
    if (r.horizon_s == null) return h("span", { class: "faint", text: "–" });
    const minutes = Math.round(r.horizon_s / 60);
    const options = [...new Set([...AHEAD_MINUTES, minutes])].sort((a, b) => a - b);
    const select = h("select", { class: "input compact", "aria-label": `${r.title}: warn how far ahead` },
      options.map((m) => h("option", { value: m, text: aheadLabel(m) })));
    select.value = String(minutes);
    select.addEventListener("change", () => save(r, { horizon_minutes: Number(select.value) },
      () => (select.value = String(minutes))));
    return select;
  }

  async function save(r, change, revert) {
    try {
      const updated = await api(`/api/rules/${encodeURIComponent(r.kind)}`, { method: "PUT", body: change });
      apply(updated);
      toast(`Saved: ${updated.title}`);
    } catch (err) {
      revert();
      toast(err.message, "error");
    }
  }

  async function reset(r) {
    try {
      apply(await api(`/api/rules/${encodeURIComponent(r.kind)}`, { method: "DELETE" }));
      toast(`${r.title} is back to its defaults`);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function apply(updated) {
    rows.set(updated.kind, updated);
    if (updated.threshold != null && updated.kind !== "app_leak") thresholds[updated.metric] = updated.threshold;
    render();
  }

  function render() {
    table.setRows([...rows.values()].filter((r) => `${r.title} ${r.source}`.toLowerCase().includes(query)));
  }

  render();
  return el;
}

function notificationsCard(data, reload) {
  const configured = data.channels.filter((c) => c.target);
  const rows = data.channels.map((c) => h("div", { class: "channel" },
    h("b", { text: CHANNELS[c.channel].label }),
    c.target
      ? h("span", { class: "mono", text: c.target + (c.server ? ` via ${c.server}` : "") + (c.signed ? " · signed" : "") })
      : h("span", { class: "faint", text: "Not set up" }),
    c.target ? badge("ok", "On") : badge("", "Off")));

  const test = button({ label: "Send test message", iconName: "bell", kind: "primary", disabled: !configured.length });
  test.addEventListener("click", () => withBusy(test, async () => {
    try {
      const { results } = await api("/api/notifications/test", { method: "POST" });
      for (const r of results) {
        toast(r.ok ? `${CHANNELS[r.channel].label}: sent` : `${CHANNELS[r.channel].label}: failed (${r.error})`, r.ok ? "ok" : "error");
      }
      reload();
    } catch (err) {
      toast(err.message, "error");
    }
  }));

  const events = data.events.map((e) => EVENT_LABELS[e]);
  const when = events.length > 1 ? `${events.slice(0, -1).join(", ")} or ${events.at(-1)}` : events[0];
  const rules = h("p", { class: "muted", text: `Sent when an incident is ${when}, `
    + `for ${data.min_severity === "critical" ? "critical incidents only" : "warnings and critical incidents"}. `
    + (data.links ? "Messages link back to the dashboard." : "Set PULSEOPS_PUBLIC_URL to add a link back to the dashboard.") });

  const body = h("div", { class: "form-grid" }, h("div", { class: "channels" }, rows), rules);
  if (!configured.length) {
    body.append(h("p", { class: "muted", text: "Add one or more of these to .env and restart:" }),
      ...Object.values(CHANNELS).map((c) => codeBlock(c.env)),
      codeBlock("PULSEOPS_NOTIFY_EMAIL=oncall@example.com"), codeBlock("PULSEOPS_NOTIFY_EMAIL_FROM=pulseops@example.com"));
  }
  body.append(h("div", {}, test));
  const el = card({ title: "Notifications", iconName: "bell", body });

  const log = dataTable({
    empty: "Nothing sent yet.",
    rows: data.log,
    columns: [
      { key: "ts", label: "When", render: (r) => clockTime(r.ts, true) },
      { key: "channel", label: "Channel", render: (r) => CHANNELS[r.channel]?.label || r.channel },
      { key: "event", label: "Event", render: (r) => (r.event === "test" ? "Test message"
        : `${r.title || `Incident #${r.incident_id}`} ${EVENT_LABELS[r.event] || r.event}`) },
      { key: "ok", label: "Result", render: (r) => (r.ok ? badge("ok", "Sent") : badge("critical", r.error || "Failed")) },
    ],
  });
  const history = card({ title: "Recently sent", iconName: "clock", body: null, className: "flush" });
  history.querySelector(".card-body").append(log.el);
  return h("div", { class: "stack" }, el, history);
}
