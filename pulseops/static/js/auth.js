// Sign-in and password-reset pages.
import { api } from "./api.js";
import { button, codeBlock, field, passwordInput, passwordStrength, withBusy } from "./components.js";
import { h } from "./dom.js";
import { icon } from "./icons.js";

const root = document.getElementById("auth");

function brand() {
  return h("div", { class: "brand" }, h("span", { class: "brand-mark" }, icon("activity", { size: 18 })),
    h("span", {}, "Pulse", h("em", { text: "Ops" })));
}

function alertBox(kind = "") {
  return h("div", { class: `alert ${kind}`.trim(), role: "alert", hidden: true }, icon(kind === "ok" ? "checkCircle" : kind === "info" ? "info" : "alert"), h("span"));
}

function showAlert(box, message) {
  box.lastChild.textContent = message || "";
  box.hidden = !message;
}

async function loginPage() {
  const notice = alertBox();
  const username = field({ id: "username", label: "Username",
    input: h("input", { class: "input", name: "username", autocomplete: "username", required: true, maxlength: "64", autocapitalize: "none" }) });
  const password = field({ id: "password", label: "Password", input: passwordInput({ autocomplete: "current-password", name: "password" }) });
  const submit = button({ label: "Sign in", kind: "primary", type: "submit" });
  const form = h("form", { novalidate: true }, notice, username.el, password.el, submit);

  const card = h("div", { class: "card auth-card" }, brand(), h("h1", { text: "Welcome back" }),
    h("p", { class: "lead", text: "Sign in to see your systems." }), form,
    h("p", { class: "auth-foot", text: "Forgot your password? Ask an admin for a reset link." }));
  root.replaceChildren(card);
  username.input.focus();

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    showAlert(notice, "");
    if (!username.input.value.trim() || !password.input.value) {
      showAlert(notice, "Enter your username and password.");
      return;
    }
    withBusy(submit, async () => {
      try {
        await api("/api/auth/login", { method: "POST", redirectOn401: false,
          body: { username: username.input.value.trim(), password: password.input.value } });
        window.location.assign("/");
      } catch (err) {
        showAlert(notice, err.message);
        password.input.value = "";
        password.input.focus();
      }
    });
  });

  const status = await api("/api/auth/status", { redirectOn401: false }).catch(() => null);
  if (status?.setup_required) {
    const setup = h("div", { class: "alert info" }, icon("info"), h("div", {},
      h("b", { text: "No accounts yet. " }), "Create the first admin in a terminal, then sign in:",
      codeBlock("pulseops users add admin --role admin")));
    form.before(setup);
  }
}

function resetPage() {
  // The token is in the URL fragment, which browsers never send to a server. Read it, then hide it.
  const token = new URLSearchParams(window.location.hash.slice(1)).get("token") || "";
  history.replaceState(null, "", "/reset");

  const notice = alertBox();
  const next = field({ id: "new-password", label: "New password", hint: "At least 12 characters. A short sentence works well.",
    input: passwordInput({ autocomplete: "new-password" }) });
  const repeat = field({ id: "repeat-password", label: "Repeat password", input: passwordInput({ autocomplete: "new-password" }) });
  const meter = h("div", { class: "strength", "aria-hidden": "true" }, h("i"));
  next.input.addEventListener("input", () => (meter.className = `strength s${passwordStrength(next.input.value)}`));
  const submit = button({ label: "Set new password", kind: "primary", type: "submit" });
  const form = h("form", { novalidate: true }, notice, next.el, meter, repeat.el, submit);
  const card = h("div", { class: "card auth-card" }, brand(), h("h1", { text: "Choose a new password" }),
    h("p", { class: "lead", text: "You'll be signed out everywhere else." }), form);
  root.replaceChildren(card);

  if (!/^[A-Za-z0-9_-]{20,128}$/.test(token)) {
    form.replaceChildren(h("div", { class: "alert" }, icon("alert"),
      h("span", { text: "This link is incomplete. Ask your admin for a new reset link." })));
    return;
  }
  next.input.focus();

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    showAlert(notice, "");
    repeat.setError("");
    if (next.input.value !== repeat.input.value) {
      repeat.setError("The passwords don't match.");
      repeat.input.focus();
      return;
    }
    withBusy(submit, async () => {
      try {
        await api("/api/auth/reset", { method: "POST", redirectOn401: false, body: { token, new_password: next.input.value } });
        form.replaceChildren(h("div", { class: "alert ok" }, icon("checkCircle"), h("span", { text: "Password changed." })),
          h("a", { class: "btn primary", href: "/login", text: "Go to sign in" }));
      } catch (err) {
        showAlert(notice, err.message);
      }
    });
  });
}

if (root.dataset.page === "reset") resetPage();
else loginPage();
