export function apiBase() {
  const isLocalStatic =
    (window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1") &&
    window.location.port === "5500";
  return isLocalStatic ? "http://127.0.0.1:8000" : "";
}

export function apiUrl(path) {
  return `${apiBase()}${path}`;
}

export function authHeaders() {
  return { "Content-Type": "application/json" };
}

export async function apiFetch(path, options = {}) {
  const response = await fetch(apiUrl(path), {
    credentials: "include",
    ...options,
    headers: {
      ...authHeaders(),
      ...(options.headers || {}),
    },
  });

  const isJson = (response.headers.get("content-type") || "").includes("application/json");
  const payload = isJson ? await response.json() : null;

  return { response, payload };
}
