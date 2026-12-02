const ACCESS_TOKEN_KEY = "focusbuddy-access-token";
const LEGACY_SESSION_KEY = "focusbuddy-session";

let memoryToken = "";
const authClearedListeners = new Set();

function clearLegacyFlag() {
  try {
    window.localStorage.removeItem(LEGACY_SESSION_KEY);
  } catch (_error) {
    // Ignore storage access failures.
  }
}

export function parseJwtPayload(token) {
  try {
    const parts = String(token || "").split(".");
    if (parts.length !== 3) {
      return null;
    }
    const base64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), "=");
    const json = atob(padded);
    const parsed = JSON.parse(json);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch (_error) {
    return null;
  }
}

export function isTokenExpired(token) {
  const payload = parseJwtPayload(token);
  if (!payload || typeof payload.exp !== "number") {
    return true;
  }
  return payload.exp * 1000 <= Date.now();
}

export function getAccessToken() {
  clearLegacyFlag();

  let token = memoryToken;
  if (!token) {
    try {
      token = window.sessionStorage.getItem(ACCESS_TOKEN_KEY) || "";
    } catch (_error) {
      token = "";
    }
  }

  if (!token) {
    return "";
  }

  if (isTokenExpired(token)) {
    clearAuthSession();
    return "";
  }

  memoryToken = token;
  return token;
}

export function setAccessToken(token) {
  clearLegacyFlag();
  const normalized = String(token || "").trim();
  memoryToken = normalized;
  try {
    if (normalized) {
      window.sessionStorage.setItem(ACCESS_TOKEN_KEY, normalized);
    } else {
      window.sessionStorage.removeItem(ACCESS_TOKEN_KEY);
    }
  } catch (_error) {
    // Ignore storage access failures.
  }
}

export function clearAuthSession() {
  memoryToken = "";
  clearLegacyFlag();
  try {
    window.sessionStorage.removeItem(ACCESS_TOKEN_KEY);
  } catch (_error) {
    // Ignore storage access failures.
  }
  for (const listener of authClearedListeners) {
    try {
      listener();
    } catch (_error) {
      // Ignore listener errors.
    }
  }
}

export function onAuthCleared(listener) {
  authClearedListeners.add(listener);
  return () => {
    authClearedListeners.delete(listener);
  };
}
