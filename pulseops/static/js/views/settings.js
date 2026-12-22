import { api } from "../api.js";
import { badge, button, card, codeBlock, dataTable, emptyState, toast, withBusy } from "../components.js";
import { clockTime, h } from "../dom.js";

const CHANNELS = {
  webhook: { label: "Webhook", env: "PULSEOPS_NOTIFY_WEBHOOK=https://example.com/hooks/pulseops" },
  slack: { label: "Slack", env: "PULSEOPS_NOTIFY_SLACK=https://hooks.slack.com/services/…" },
  email: { label: "Email", env: "PULSEOPS_SMTP_URL=smtps://user:<password>@smtp.example.com:465" },
};
const EVENT_LABELS = { opened: "opened", escalated: "became critical", resolved: "resolved", test: "test" };

export default {
  path: "/settings",
  title: "Settings",
  subtitle: "Where incident alerts go. Set in the .env file next to PulseOps; shown here so you can check them.",
  iconName: "bell",
  adminOnly: true,

  mount(root, { me }) {
    if (me.role !== "admin") {
      root.append(emptyState({ iconName: "lock", title: "Admins only", body: "Ask an admin to change settings." }));
      return {};
    }
    const holder = h("div", { class: "stack" });
    root.append(holder);
    const load = async () => holder.replaceChildren(notificationsCard(await api("/api/notifications"), load));
    load();
    return {};
  },
};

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
