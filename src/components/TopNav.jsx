import { NavLink, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import TextScramble from "./TextScramble";

const tabs = [
  { to: "/dashboard", label: "Dashboard" },
  { to: "/velocity", label: "Velocity" },
  { to: "/history", label: "History" },
  { to: "/todo", label: "To-Do" },
  { to: "/calendar", label: "Calendar" },
  { to: "/summarizer", label: "Summarizer" },
  { to: "/contact", label: "Contact" },
];

export default function TopNav() {
  const { isAuthenticated, user, logout } = useAuth();
  const navigate = useNavigate();

  if (!isAuthenticated) {
    return null;
  }

  const handleLogout = async () => {
    await logout();
    navigate("/login", { replace: true });
  };

  return (
    <nav className="mx-auto mb-4 flex w-full max-w-7xl flex-wrap items-center justify-between gap-3 px-4 pt-4 md:px-8">
      <div className="flex flex-wrap gap-2">
        {tabs.map((tab) => (
          <NavLink
            key={tab.to}
            to={tab.to}
            className={({ isActive }) =>
              [
                "rounded-full border px-4 py-1.5 text-xs tracking-[0.16em] uppercase transition",
                isActive
                  ? "border-cyan-300/60 bg-cyan-300/15 text-cyan-100"
                  : "border-white/15 bg-white/5 text-zinc-300 hover:border-cyan-300/40 hover:text-cyan-100",
              ].join(" ")
            }
          >
            <TextScramble text={tab.label.toUpperCase()} />
          </NavLink>
        ))}
      </div>

      <div className="flex items-center gap-3">
        <span className="max-w-[220px] truncate text-xs text-zinc-400" title={user?.email || user?.id || ""}>
          {user?.email || user?.name || user?.id}
        </span>
        <button
          type="button"
          onClick={handleLogout}
          className="rounded-full border border-white/15 bg-white/5 px-3.5 py-1.5 text-xs uppercase tracking-[0.14em] text-zinc-200 transition hover:border-rose-300/50 hover:bg-rose-400/10 hover:text-rose-200"
        >
          Sign out
        </button>
      </div>
    </nav>
  );
}
