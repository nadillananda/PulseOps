import { api } from "../api.js";
import { badge, button, card, codeBlock, confirmDialog, dataTable, emptyState, field, modal, passwordInput,
  passwordStrength, searchBox, toast, toggleSwitch, withBusy } from "../components.js";
import { h, timeAgo } from "../dom.js";

export default {
  path: "/users",
  title: "Users",
  subtitle: "Who can sign in, and what they can change. Admins manage users; viewers can only look.",
  iconName: "users",
  adminOnly: true,

  mount(root, { me, params, setParams }) {
    if (me.role !== "admin") {
      root.append(emptyState({ iconName: "lock", title: "Admins only", body: "Ask an admin if you need an account changed." }));
      return {};
    }
    let users = [];
    let query = params.get("q") || "";

    const table = dataTable({
      sortKey: "username",
      sortDir: "asc",
      columns: [
        { key: "username", label: "User", sortable: true, render: (u) => h("div", { class: "user-cell" },
          h("span", { class: "avatar", text: u.username[0] }), h("b", { text: u.username }),
          u.id === me.id && h("span", { class: "tag", text: "You" })) },
        { key: "role", label: "Role", sortable: true, render: roleCell },
        { key: "is_active", label: "Active", render: activeCell },
        { key: "last_login_ts", label: "Last sign-in", sortable: true,
          render: (u) => h("span", { class: "muted", text: u.last_login_ts ? timeAgo(u.last_login_ts) : "Never" }) },
        { key: "actions", label: "", align: "right", render: actionsCell },
      ],
      empty: "No users match your search.",
    });

    const search = searchBox({ placeholder: "Search users", value: query, onInput: (q) => {
      query = q;
      setParams({ q });
      render();
    } });
    const add = button({ label: "Add user", iconName: "plus", kind: "primary", onClick: openAddUser });
    const box = card({ title: "Accounts", iconName: "users", body: h("div", { class: "toolbar" }, search.el, h("span", { class: "grow" }), add) });
    box.append(table.el);
    root.append(box);

    async function load() {
      users = await api("/api/users");
      render();
    }

    function render() {
      const q = query.toLowerCase();
      table.setRows(users.filter((u) => u.username.toLowerCase().includes(q)));
    }

    function roleCell(u) {
      if (u.id === me.id) return badge("admin", "Admin");
      const select = h("select", { class: "input compact", "aria-label": `Role of ${u.username}` },
        h("option", { value: "viewer", text: "Viewer" }), h("option", { value: "admin", text: "Admin" }));
      select.value = u.role;
      select.addEventListener("change", () => save(u, { role: select.value }, () => (select.value = u.role)));
      return select;
    }

    function activeCell(u) {
      return toggleSwitch({ checked: Boolean(u.is_active), disabled: u.id === me.id, label: `${u.username} can sign in`,
        onChange: (checked, input) => save(u, { is_active: checked }, () => (input.checked = !checked)) });
    }

    function actionsCell(u) {
      if (u.id === me.id) return "";
      return h("div", { class: "toolbar" },
        button({ iconName: "key", kind: "ghost", size: "sm", title: `Create a password reset link for ${u.username}`,
          onClick: () => resetLink(u) }),
        button({ iconName: "trash", kind: "ghost", size: "sm", title: `Delete ${u.username}`, onClick: () => remove(u) }));
    }

    async function save(u, change, revert) {
      try {
        await api(`/api/users/${u.id}`, { method: "PATCH", body: change });
        toast(`Updated ${u.username}. They'll need to sign in again.`);
        await load();
      } catch (err) {
        revert();
        toast(err.message, "error");
      }
    }

    async function remove(u) {
      const ok = await confirmDialog({ title: `Delete ${u.username}?`, danger: true, confirmLabel: "Delete user",
        message: "They are signed out right away and can't sign in again. This can't be undone." });
      if (!ok) return;
      try {
        await api(`/api/users/${u.id}`, { method: "DELETE" });
        toast(`Deleted ${u.username}`);
        await load();
      } catch (err) {
        toast(err.message, "error");
      }
    }

    async function resetLink(u) {
      try {
        const { url, expires_in: ttl } = await api(`/api/users/${u.id}/reset-link`, { method: "POST" });
        modal({ title: `Reset link for ${u.username}`, body: h("div", { class: "form-grid" },
          h("p", { class: "muted", text: `Send this link to ${u.username} privately. It works once and expires in ${Math.round(ttl / 60)} minutes.` }),
          codeBlock(url)) });
      } catch (err) {
        toast(err.message, "error");
      }
    }

    function openAddUser() {
      const username = field({ id: "new-username", label: "Username", hint: "3-32 characters: letters, digits, . _ -",
        input: h("input", { class: "input", autocomplete: "off", maxlength: "32", required: true }) });
      const role = field({ id: "new-role", label: "Role",
        input: h("select", { class: "input" }, h("option", { value: "viewer", text: "Viewer — can view dashboards" }),
          h("option", { value: "admin", text: "Admin — can also manage users" })) });
      const password = field({ id: "new-password", label: "Temporary password",
        hint: "At least 12 characters. They can change it under Account.", input: passwordInput({ autocomplete: "new-password" }) });
      const meter = h("div", { class: "strength", "aria-hidden": "true" }, h("i"));
      password.input.addEventListener("input", () => (meter.className = `strength s${passwordStrength(password.input.value)}`));
      const submit = button({ label: "Create user", kind: "primary", type: "submit" });
      const form = h("form", { class: "form-grid", novalidate: true }, username.el, role.el, password.el, meter);
      const dialog = modal({ title: "Add user", body: form, actions: [button({ label: "Cancel", onClick: () => dialog.close() }), submit] });
      submit.setAttribute("form", "add-user-form");
      form.id = "add-user-form";
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        username.setError("");
        password.setError("");
        withBusy(submit, async () => {
          try {
            await api("/api/users", { method: "POST", body: {
              username: username.input.value.trim(), password: password.input.value, role: role.input.value } });
            dialog.close();
            toast(`Created ${username.input.value.trim()}`);
            await load();
          } catch (err) {
            const target = err.fields.some((f) => f.field === "username") || /username/i.test(err.message) ? username : password;
            target.setError(err.fields.length ? "Check this field." : err.message);
            target.input.focus();
          }
        });
      });
    }

    load();
    return {};
  },
};
