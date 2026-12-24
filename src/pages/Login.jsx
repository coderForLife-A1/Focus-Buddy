import { useEffect, useRef, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { apiFetch } from "../lib/api";
import { GLASS_PANEL, PAGE_SHELL_STYLE, SEMANTIC_STATUS_STYLES } from "../lib/uiTheme";

export default function LoginPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const { isAuthenticated, isChecking, msalEnabled, login, register, setSessionFromToken } = useAuth();

  const [mode, setMode] = useState("login");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const [fieldErrors, setFieldErrors] = useState({ email: false, password: false });
  const [isSubmitting, setIsSubmitting] = useState(false);

  const emailRef = useRef(null);
  const passwordRef = useRef(null);

  const targetPath = location.state?.from?.pathname || "/dashboard";

  useEffect(() => {
    const hash = window.location.hash || "";
    if (!hash || hash.length < 2) {
      return;
    }

    const params = new URLSearchParams(hash.slice(1));
    const accessToken = params.get("access_token");
    const oauthError = params.get("error");

    window.history.replaceState(null, "", window.location.pathname + window.location.search);

    if (oauthError) {
      setError(oauthError);
      return;
    }

    if (accessToken) {
      setIsSubmitting(true);
      setSessionFromToken(accessToken)
        .then(() => {
          navigate(targetPath, { replace: true });
        })
        .catch((err) => {
          setError(err.message || "Microsoft sign-in verification failed.");
        })
        .finally(() => {
          setIsSubmitting(false);
        });
    }
  }, [navigate, setSessionFromToken, targetPath]);

  if (!isChecking && isAuthenticated) {
    return <Navigate to={targetPath} replace />;
  }

  const switchMode = (nextMode) => {
    setMode(nextMode);
    setError("");
    setFieldErrors({ email: false, password: false });
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (isSubmitting) {
      return;
    }

    const trimmedEmail = email.trim();
    const isEmailValid = /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(trimmedEmail);
    const minPasswordLen = mode === "register" ? 8 : 1;
    const isPasswordValid = password.length >= minPasswordLen;

    if (!isEmailValid || !isPasswordValid) {
      setFieldErrors({ email: !isEmailValid, password: !isPasswordValid });
      if (!isEmailValid) {
        setError("Please enter a valid email address.");
        emailRef.current?.focus();
      } else {
        setError(
          mode === "register"
            ? "Password must be at least 8 characters long."
            : "Please enter your password."
        );
        passwordRef.current?.focus();
      }
      return;
    }

    setFieldErrors({ email: false, password: false });
    setError("");
    setIsSubmitting(true);

    try {
      if (mode === "register") {
        await register({ email: trimmedEmail, password, name: name.trim() || undefined });
      } else {
        await login({ email: trimmedEmail, password });
      }
      navigate(targetPath, { replace: true });
    } catch (err) {
      setError(err.message || "Authentication failed.");
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleMicrosoftSignIn = async () => {
    if (isSubmitting) {
      return;
    }
    setError("");
    setIsSubmitting(true);
    try {
      const { response, payload } = await apiFetch("/api/auth/msal/login?next=/login", {
        method: "GET",
        skipAuthRedirect: true,
      });
      if (!response.ok || !payload?.authUrl) {
        throw new Error(payload?.detail || payload?.error || "Unable to start Microsoft sign-in.");
      }
      window.location.assign(payload.authUrl);
    } catch (err) {
      setError(err.message || "Microsoft sign-in failed.");
      setIsSubmitting(false);
    }
  };

  return (
    <main
      className="flex min-h-screen items-center justify-center px-6 text-zinc-100"
      style={{
        ...PAGE_SHELL_STYLE,
        fontFamily: "JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, Monaco, monospace",
      }}
    >
      <div className={`w-full max-w-md ${GLASS_PANEL} p-8`}>
        <div className="text-2xl text-cyan-400">&gt;_</div>
        <h1 id="auth-heading" className="mt-3 font-mono text-3xl text-cyan-300">
          {mode === "register" ? "Create account" : "Sign in"}
        </h1>
        <p className="mt-2 text-sm text-zinc-400">
          {mode === "register"
            ? "Create a Focus Buddy account to secure your workspace."
            : "Access your Focus Buddy workspace."}
        </p>

        <div className="mt-6 grid grid-cols-2 gap-2 rounded-xl border border-white/10 bg-[#111114] p-1">
          <button
            type="button"
            onClick={() => switchMode("login")}
            aria-pressed={mode === "login"}
            className={`min-h-[44px] rounded-lg px-3 py-2 text-xs uppercase tracking-[0.16em] transition ${
              mode === "login"
                ? "bg-cyan-400/20 text-cyan-200 border border-cyan-300/40"
                : "text-zinc-400 hover:text-zinc-200"
            }`}
          >
            Sign in
          </button>
          <button
            type="button"
            onClick={() => switchMode("register")}
            aria-pressed={mode === "register"}
            className={`min-h-[44px] rounded-lg px-3 py-2 text-xs uppercase tracking-[0.16em] transition ${
              mode === "register"
                ? "bg-cyan-400/20 text-cyan-200 border border-cyan-300/40"
                : "text-zinc-400 hover:text-zinc-200"
            }`}
          >
            Register
          </button>
        </div>

        <form
          method="POST"
          action={mode === "register" ? "/api/auth/register" : "/api/auth/login"}
          aria-labelledby="auth-heading"
          onSubmit={handleSubmit}
          noValidate
          className="mt-6 space-y-4"
        >
          {mode === "register" ? (
            <div className="flex flex-col gap-1.5 text-left">
              <label htmlFor="name" className="text-xs uppercase tracking-[0.2em] text-zinc-400">
                Full name
              </label>
              <input
                id="name"
                name="name"
                type="text"
                autoComplete="name"
                enterKeyHint="next"
                value={name}
                onChange={(event) => setName(event.target.value)}
                className="min-h-[48px] w-full rounded-xl border border-white/10 bg-[#111114] px-3 py-2 text-base text-zinc-100 placeholder:text-zinc-500 focus:border-cyan-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-cyan-300"
                placeholder="Ada Lovelace"
              />
            </div>
          ) : null}

          <div className="flex flex-col gap-1.5 text-left">
            <label htmlFor="email" className="text-xs uppercase tracking-[0.2em] text-zinc-400">
              Email <span aria-hidden="true">*</span>
            </label>
            <input
              ref={emailRef}
              id="email"
              name="email"
              type="email"
              required
              autoComplete="email"
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              enterKeyHint="next"
              aria-invalid={fieldErrors.email ? "true" : undefined}
              aria-describedby={error ? "auth-error" : undefined}
              value={email}
              onChange={(event) => {
                setEmail(event.target.value);
                if (fieldErrors.email) {
                  setFieldErrors((prev) => ({ ...prev, email: false }));
                  setError("");
                }
              }}
              className="min-h-[48px] w-full rounded-xl border border-white/10 bg-[#111114] px-3 py-2 text-base text-zinc-100 placeholder:text-zinc-500 focus:border-cyan-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-cyan-300"
              placeholder="you@example.com"
            />
          </div>

          <div className="flex flex-col gap-1.5 text-left">
            <div className="flex items-center justify-between">
              <label htmlFor="password" className="text-xs uppercase tracking-[0.2em] text-zinc-400">
                Password <span aria-hidden="true">*</span>
              </label>
              <button
                type="button"
                aria-pressed={showPassword}
                aria-label={showPassword ? "Hide password" : "Show password"}
                onClick={() => setShowPassword((prev) => !prev)}
                className="text-xs text-cyan-300 hover:text-cyan-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-cyan-300"
              >
                {showPassword ? "Hide" : "Show"}
              </button>
            </div>
            <input
              ref={passwordRef}
              id="password"
              name="password"
              type={showPassword ? "text" : "password"}
              required
              minLength={mode === "register" ? 8 : 1}
              autoComplete={mode === "register" ? "new-password" : "current-password"}
              enterKeyHint="done"
              aria-invalid={fieldErrors.password ? "true" : undefined}
              aria-describedby={
                [mode === "register" ? "password-constraints" : "", error ? "auth-error" : ""]
                  .filter(Boolean)
                  .join(" ") || undefined
              }
              value={password}
              onChange={(event) => {
                setPassword(event.target.value);
                if (fieldErrors.password) {
                  setFieldErrors((prev) => ({ ...prev, password: false }));
                  setError("");
                }
              }}
              className="min-h-[48px] w-full rounded-xl border border-white/10 bg-[#111114] px-3 py-2 text-base text-zinc-100 placeholder:text-zinc-500 focus:border-cyan-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-cyan-300"
              placeholder={mode === "register" ? "Minimum 8 characters" : "Enter your password"}
            />
            {mode === "register" ? (
              <p id="password-constraints" className="text-xs text-zinc-400">
                Use at least 8 characters.
              </p>
            ) : null}
          </div>

          <div aria-live="polite">
            {error ? (
              <p id="auth-error" role="alert" className={`rounded-xl border px-3 py-2 text-sm ${SEMANTIC_STATUS_STYLES.error}`}>
                {error}
              </p>
            ) : null}
          </div>

          <button
            type="submit"
            disabled={isSubmitting}
            className="mt-2 min-h-[48px] w-full rounded-xl bg-cyan-400 px-4 py-3 text-sm font-medium text-[#071017] transition hover:bg-cyan-300 disabled:opacity-60"
          >
            {isSubmitting
              ? mode === "register"
                ? "Creating account..."
                : "Signing in..."
              : mode === "register"
                ? "Create account"
                : "Sign in"}
          </button>
        </form>

        {msalEnabled ? (
          <div className="mt-4 border-t border-white/10 pt-4">
            <button
              type="button"
              disabled={isSubmitting}
              onClick={handleMicrosoftSignIn}
              className="min-h-[48px] w-full rounded-xl border border-white/15 bg-white/5 px-4 py-3 text-sm font-medium text-zinc-100 transition hover:border-cyan-300/40 hover:bg-white/10 disabled:opacity-60"
            >
              Sign in with Microsoft
            </button>
          </div>
        ) : null}
      </div>
    </main>
  );
}
