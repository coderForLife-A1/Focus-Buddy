import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { apiFetch } from "../lib/api";
import {
  clearAuthSession,
  getAccessToken,
  onAuthCleared,
  setAccessToken,
} from "../lib/auth";

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [token, setToken] = useState(() => getAccessToken());
  const [user, setUser] = useState(null);
  const [isChecking, setIsChecking] = useState(() => Boolean(getAccessToken()));
  const [msalEnabled, setMsalEnabled] = useState(false);

  const verifyStoredToken = useCallback(async (candidateToken) => {
    if (!candidateToken) {
      setUser(null);
      setToken("");
      setIsChecking(false);
      return null;
    }

    setAccessToken(candidateToken);
    setToken(candidateToken);
    setIsChecking(true);

    try {
      const { response, payload } = await apiFetch("/api/auth/me", {
        method: "GET",
        headers: {
          Authorization: `Bearer ${candidateToken}`,
        },
      });

      if (!response.ok || !payload?.user?.id) {
        clearAuthSession();
        setUser(null);
        setToken("");
        return null;
      }

      setUser(payload.user);
      return payload.user;
    } catch (_error) {
      clearAuthSession();
      setUser(null);
      setToken("");
      return null;
    } finally {
      setIsChecking(false);
    }
  }, []);

  useEffect(() => {
    const unsubscribe = onAuthCleared(() => {
      setUser(null);
      setToken("");
      setIsChecking(false);
    });

    const initialToken = getAccessToken();
    if (initialToken) {
      verifyStoredToken(initialToken);
    } else {
      setIsChecking(false);
    }

    apiFetch("/api/auth/config", { method: "GET", skipAuthRedirect: true })
      .then(({ response, payload }) => {
        if (response.ok && payload) {
          setMsalEnabled(Boolean(payload.msalEnabled));
        }
      })
      .catch(() => {
        setMsalEnabled(false);
      });

    return unsubscribe;
  }, [verifyStoredToken]);

  const login = useCallback(async ({ email, password }) => {
    const { response, payload } = await apiFetch("/api/auth/login", {
      method: "POST",
      skipAuthRedirect: true,
      body: JSON.stringify({ email, password }),
    });

    if (!response.ok || !payload?.access_token) {
      throw new Error(payload?.detail || payload?.error || "Invalid email or password.");
    }

    setAccessToken(payload.access_token);
    setToken(payload.access_token);
    setUser(payload.user || null);
    setIsChecking(false);
    return payload;
  }, []);

  const register = useCallback(async ({ email, password, name }) => {
    const { response, payload } = await apiFetch("/api/auth/register", {
      method: "POST",
      skipAuthRedirect: true,
      body: JSON.stringify({ email, password, name }),
    });

    if (!response.ok || !payload?.access_token) {
      throw new Error(payload?.detail || payload?.error || "Unable to create account.");
    }

    setAccessToken(payload.access_token);
    setToken(payload.access_token);
    setUser(payload.user || null);
    setIsChecking(false);
    return payload;
  }, []);

  const setSessionFromToken = useCallback(
    async (nextToken) => {
      const verifiedUser = await verifyStoredToken(nextToken);
      if (!verifiedUser) {
        throw new Error("Authentication token could not be verified.");
      }
      return verifiedUser;
    },
    [verifyStoredToken]
  );

  const logout = useCallback(async () => {
    try {
      await apiFetch("/api/auth/logout", { method: "POST", skipAuthRedirect: true });
    } catch (_error) {
      // Ignore logout request errors when clearing local session.
    }
    clearAuthSession();
    setUser(null);
    setToken("");
    setIsChecking(false);
  }, []);

  const value = useMemo(
    () => ({
      user,
      token,
      isAuthenticated: Boolean(token && user?.id),
      isChecking,
      msalEnabled,
      login,
      register,
      logout,
      setSessionFromToken,
    }),
    [user, token, isChecking, msalEnabled, login, register, logout, setSessionFromToken]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
