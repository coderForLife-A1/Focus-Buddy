import { useEffect, Suspense, lazy } from "react";
import { BrowserRouter, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import TopNav from "./components/TopNav";
import RequireAuth from "./components/RequireAuth";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { resetScramblePlayed } from "./lib/scramble";

const Dashboard = lazy(() => import("./components/Dashboard"));
const VelocityDashboard = lazy(() => import("./components/VelocityDashboard"));
const TodoPage = lazy(() => import("./pages/TodoPage"));
const HistoryPage = lazy(() => import("./pages/HistoryPage"));
const CalendarPage = lazy(() => import("./pages/CalendarPage"));
const SummarizerPage = lazy(() => import("./pages/SummarizerPage"));
const ContactPage = lazy(() => import("./pages/ContactPage"));
const LoginPage = lazy(() => import("./pages/Login"));

function ResetIntroRoute() {
  const navigate = useNavigate();

  useEffect(() => {
    resetScramblePlayed();
    const timeout = window.setTimeout(() => {
      navigate("/dashboard", { replace: true });
    }, 200);

    return () => window.clearTimeout(timeout);
  }, [navigate]);

  return <Navigate to="/dashboard" replace />;
}

function RootRedirect() {
  const { isAuthenticated, isChecking } = useAuth();

  if (isChecking) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#0a0a0c] px-6 text-sm text-zinc-400">
        Verifying session...
      </div>
    );
  }

  return <Navigate to={isAuthenticated ? "/dashboard" : "/login"} replace />;
}

export default function App() {
  useEffect(() => {
    const resetOnExit = () => {
      resetScramblePlayed();
    };

    window.addEventListener("beforeunload", resetOnExit);
    window.addEventListener("pagehide", resetOnExit);

    return () => {
      window.removeEventListener("beforeunload", resetOnExit);
      window.removeEventListener("pagehide", resetOnExit);
      resetOnExit();
    };
  }, []);

  return (
    <BrowserRouter>
      <AuthProvider>
        <AppShell />
      </AuthProvider>
    </BrowserRouter>
  );
}

function AppShell() {
  return (
    <>
      <TopNav />
      <Suspense
        fallback={
          <div className="px-6 py-10 text-sm text-zinc-400">
            Loading page...
          </div>
        }
      >
        <Routes>
          <Route path="/" element={<RootRedirect />} />
          <Route path="/login" element={<LoginPage />} />
          <Route
            path="/dashboard"
            element={
              <RequireAuth>
                <Dashboard />
              </RequireAuth>
            }
          />
          <Route
            path="/velocity"
            element={
              <RequireAuth>
                <VelocityDashboard />
              </RequireAuth>
            }
          />
          <Route
            path="/todo"
            element={
              <RequireAuth>
                <TodoPage />
              </RequireAuth>
            }
          />
          <Route
            path="/history"
            element={
              <RequireAuth>
                <HistoryPage />
              </RequireAuth>
            }
          />
          <Route
            path="/calendar"
            element={
              <RequireAuth>
                <CalendarPage />
              </RequireAuth>
            }
          />
          <Route
            path="/summarizer"
            element={
              <RequireAuth>
                <SummarizerPage />
              </RequireAuth>
            }
          />
          <Route
            path="/contact"
            element={
              <RequireAuth>
                <ContactPage />
              </RequireAuth>
            }
          />
          <Route
            path="/reset-intro"
            element={
              <RequireAuth>
                <ResetIntroRoute />
              </RequireAuth>
            }
          />
          <Route path="*" element={<RootRedirect />} />
        </Routes>
      </Suspense>
    </>
  );
}
