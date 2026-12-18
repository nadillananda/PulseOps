// Small fetch wrapper: JSON in and out, CSRF header on changes, readable errors.

let csrfToken = "";

export function setCsrfToken(token) {
  csrfToken = token;
}

export class ApiError extends Error {
  constructor(status, message, fields = []) {
    super(message);
    this.status = status;
    this.fields = fields;
  }
}

/** api("/api/users", { method: "POST", body: {...} }). A 401 sends the user to sign in. */
export async function api(path, { method = "GET", body, redirectOn401 = true } = {}) {
  const headers = { Accept: "application/json" };
  const init = { method, headers, credentials: "same-origin" };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  if (method !== "GET") headers["X-CSRF-Token"] = csrfToken;

  let response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new ApiError(0, "Can't reach PulseOps. Check that the server is running.");
  }
  if (response.status === 401 && redirectOn401) {
    window.location.assign("/login");
    throw new ApiError(401, "Please sign in.");
  }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = data.detail || `Request failed (${response.status}).`;
    throw new ApiError(response.status, message, data.errors || []);
  }
  return data;
}
