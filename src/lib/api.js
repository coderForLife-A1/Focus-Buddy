import { clearAuthSession, getAccessToken } from "./auth";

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
  const headers = { "Content-Type": "application/json" };
  const token = getAccessToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  return headers;
}

export async function apiFetch(path, options = {}) {
  const { skipAuthRedirect = false, ...fetchOptions } = options;

  const response = await fetch(apiUrl(path), {
    credentials: "same-origin",
    ...fetchOptions,
    headers: {
      ...authHeaders(),
      ...(fetchOptions.headers || {}),
    },
  });

  if (response.status === 401 && !skipAuthRedirect) {
    clearAuthSession();
  }

  const isJson = (response.headers.get("content-type") || "").includes("application/json");
  const payload = isJson ? await response.json() : null;

  return { response, payload };
}
