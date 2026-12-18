import { api } from "../api.js";
import { badge, button, card, field, passwordInput, passwordStrength, toast, withBusy } from "../components.js";
import { h } from "../dom.js";

export default {
  path: "/account",
  title: "Account",
  subtitle: "Your password and where you're signed in.",
  iconName: "user",

  mount(root, { me, signOut }) {
    const profile = card({ title: "Profile", iconName: "user", body: h("div", { class: "profile" },
      h("span", { class: "avatar", text: me.username[0] }),
      h("div", {}, h("b", { text: me.username }), h("div", {}, badge(me.role === "admin" ? "admin" : "", me.role)))) });

    const current = field({ id: "current-password", label: "Current password", input: passwordInput({ autocomplete: "current-password" }) });
    const next = field({ id: "new-password", label: "New password", hint: "At least 12 characters. A short sentence works well.",
      input: passwordInput({ autocomplete: "new-password" }) });
    const repeat = field({ id: "repeat-password", label: "Repeat new password", input: passwordInput({ autocomplete: "new-password" }) });
    const meter = h("div", { class: "strength", "aria-hidden": "true" }, h("i"));
    next.input.addEventListener("input", () => (meter.className = `strength s${passwordStrength(next.input.value)}`));
    const save = button({ label: "Change password", kind: "primary", type: "submit" });
    const form = h("form", { class: "form-grid", novalidate: true }, current.el, next.el, meter, repeat.el, h("div", {}, save));
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      [current, next, repeat].forEach((f) => f.setError(""));
      if (next.input.value !== repeat.input.value) {
        repeat.setError("The passwords don't match.");
        repeat.input.focus();
        return;
      }
      withBusy(save, async () => {
        try {
          await api("/api/auth/password", { method: "POST",
            body: { current_password: current.input.value, new_password: next.input.value } });
          form.reset();
          meter.className = "strength";
          toast("Password changed. Other devices were signed out.");
        } catch (err) {
          const target = /current/i.test(err.message) ? current : next;
          target.setError(err.message);
          target.input.focus();
        }
      });
    });

    const others = button({ label: "Sign out other devices", iconName: "shield" });
    others.addEventListener("click", () => withBusy(others, async () => {
      const { ended } = await api("/api/auth/sessions/end-others", { method: "POST" });
      toast(ended ? `Signed out ${ended} other session${ended > 1 ? "s" : ""}.` : "No other sessions were active.");
    }));
    const sessions = card({ title: "Sessions", iconName: "shield", body: h("div", { class: "form-grid" },
      h("p", { class: "muted", text: "Sessions end after 12 hours without activity, and after 7 days at most." }),
      h("div", {}, others)) });

    const leave = card({ title: "Sign out", iconName: "logout", className: "danger-zone", body: h("div", { class: "form-grid" },
      h("p", { class: "muted", text: "End this session on this device." }),
      h("div", {}, button({ label: "Sign out", iconName: "logout", kind: "danger", onClick: signOut }))) });

    root.append(h("div", { class: "account-grid" },
      h("div", { class: "stack" }, profile, card({ title: "Change password", iconName: "key", body: form })),
      h("div", { class: "stack" }, sessions, leave)));
    return {};
  },
};
