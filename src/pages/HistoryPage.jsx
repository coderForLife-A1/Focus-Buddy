import { useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import { useNavigate } from "react-router-dom";
import { apiFetch } from "../lib/api";
import {
  BTN_DESTRUCTIVE,
  BTN_PRIMARY,
  BTN_SECONDARY,
  GLASS_PANEL,
  INPUT_CLASS,
  PAGE_SHELL_CLASS,
  PAGE_SHELL_STYLE,
} from "../lib/uiTheme";
import { EmptyStateCard, ErrorBanner, InlineSpinner, SkeletonGrid } from "../components/UiFeedback";
import useDocumentTitleScramble from "../hooks/useDocumentTitleScramble";

const panelStaggerVariants = {
  hidden: {},
  visible: {
    transition: {
      staggerChildren: 0.2,
      delayChildren: 0.2,
    },
  },
};

const panelIntroVariants = {
  hidden: { opacity: 0, y: 20 },
  visible: {
    opacity: 1,
    y: 0,
    transition: {
      type: "spring",
      stiffness: 100,
      damping: 18,
    },
  },
};

function fmtTime(ms) {
  const seconds = Math.floor((Number(ms) || 0) / 1000);
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;

  if (h > 0) {
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function rateClass(rate) {
  if (rate >= 70) return "text-emerald-300";
  if (rate >= 40) return "text-amber-300";
  return "text-rose-300";
}

export default function HistoryPage() {
  useDocumentTitleScramble("Focus Buddy | Focus Session History");
  const navigate = useNavigate();

  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [sessions, setSessions] = useState([]);
  const [selectedSession, setSelectedSession] = useState(null);
  const [sessionSummary, setSessionSummary] = useState(null);
  const [summaryStatus, setSummaryStatus] = useState("");
  const [status, setStatus] = useState("");
  const [historyError, setHistoryError] = useState("");
  const [overview, setOverview] = useState(null);
  const [isOverviewLoading, setIsOverviewLoading] = useState(true);
  const [overviewError, setOverviewError] = useState("");
  const [isLoading, setIsLoading] = useState(true);
  const [summary, setSummary] = useState({
    total_sessions: 0,
    avg_focus_rate: 0,
    total_focus_ms: 0,
    total_distractions: 0,
  });

  const query = useMemo(() => {
    const params = new URLSearchParams();
    if (fromDate) params.set("from", fromDate);
    if (toDate) params.set("to", toDate);
    const q = params.toString();
    return q ? `?${q}` : "";
  }, [fromDate, toDate]);

  async function loadOverview() {
    setIsOverviewLoading(true);
    setOverviewError("");
    try {
      const { response, payload } = await apiFetch("/api/analytics/overview", { method: "GET" });
      if (!response.ok) {
        throw new Error(payload?.detail || payload?.error || "Could not load analytics");
      }
      setOverview(payload);
    } catch (error) {
      setOverview(null);
      setOverviewError(error.message || "Unable to load analytics.");
    } finally {
      setIsOverviewLoading(false);
    }
  }

  async function loadHistory() {
    setIsLoading(true);
    setHistoryError("");
    try {
      const { response, payload } = await apiFetch(`/api/sessions${query}`, { method: "GET" });
      if (!response.ok) {
        const reason = payload?.details?.reason || payload?.error || "Could not load history";
        throw new Error(reason);
      }

      const rows = Array.isArray(payload?.sessions) ? payload.sessions : [];
      const nextSummary = payload?.summary || {};
      const safeRate = Number(nextSummary.avg_focus_rate);
      setSessions(rows);
      setSummary({
        total_sessions: Number(nextSummary.total_sessions || 0) || 0,
        avg_focus_rate: Number.isFinite(safeRate) ? safeRate : 0,
        total_focus_ms: Number(nextSummary.total_focus_ms || 0) || 0,
        total_distractions: Number(nextSummary.total_distractions || 0) || 0,
      });
      setStatus(rows.length ? "History loaded." : "");
    } catch (error) {
      setHistoryError(error.message || "Unable to load session history right now.");
      setSessions([]);
    } finally {
      setIsLoading(false);
    }
  }

  useEffect(() => {
    loadHistory();
    loadOverview();
  }, [query]);

  useEffect(() => {
    if (!selectedSession) return undefined;
    let active = true;
    setSessionSummary(null);
    if (!selectedSession.client_session_id) {
      setSummaryStatus("No summary is available for this legacy session.");
      return () => {
        active = false;
      };
    }

    setSummaryStatus("Loading session summary...");
    apiFetch(
      `/api/sessions/${encodeURIComponent(selectedSession.client_session_id)}/summary`,
      { method: "GET" }
    )
      .then(({ response, payload }) => {
        if (!active) return;
        if (!response.ok) {
          throw new Error(payload?.detail || payload?.error || "Could not load session summary.");
        }
        setSessionSummary(payload);
        setSummaryStatus("");
      })
      .catch((error) => {
        if (active) setSummaryStatus(error.message || "Could not load session summary.");
      });

    return () => {
      active = false;
    };
  }, [selectedSession]);

  async function clearHistory() {
    const confirmed = window.confirm("Are you sure to delete session history? This cannot be undone.");
    if (!confirmed) {
      return;
    }

    setIsLoading(true);
    try {
      const { response, payload } = await apiFetch("/api/sessions", { method: "DELETE" });
      if (!response.ok) {
        const reason = payload?.details?.reason || payload?.error || "Failed to delete history";
        throw new Error(reason);
      }
      setFromDate("");
      setToDate("");
      await loadHistory();
      setStatus("All focus session history deleted.");
    } catch (error) {
      setHistoryError(error.message || "Failed to delete history.");
    } finally {
      setIsLoading(false);
    }
  }

  return (
    <section className={PAGE_SHELL_CLASS} style={PAGE_SHELL_STYLE}>
      <motion.div className="mx-auto grid max-w-7xl gap-4" variants={panelStaggerVariants} initial="hidden" animate="visible">
        <motion.div variants={panelIntroVariants} className={`${GLASS_PANEL} p-5`}>
          <h1 className="text-xl font-semibold text-cyan-100">Focus Session History</h1>
          <p className="mt-1 text-sm text-zinc-400">Filter saved focus sessions and review trends.</p>

          <div className="mt-4 flex flex-wrap gap-2">
            <input
              type="date"
              value={fromDate}
              onChange={(e) => setFromDate(e.target.value)}
              aria-label="Filter from date"
              className={INPUT_CLASS}
            />
            <input
              type="date"
              value={toDate}
              onChange={(e) => setToDate(e.target.value)}
              aria-label="Filter to date"
              className={INPUT_CLASS}
            />
            <button
              type="button"
              onClick={() => {
                setFromDate("");
                setToDate("");
              }}
              className={`${BTN_SECONDARY} h-11`}
            >
              Clear Filters
            </button>
            <button
              type="button"
              disabled={isLoading}
              onClick={loadHistory}
              className={`${BTN_PRIMARY} h-11`}
            >
              {isLoading ? "Refreshing..." : "Refresh"}
            </button>
            <button
              type="button"
              disabled={isLoading}
              onClick={clearHistory}
              className={`${BTN_DESTRUCTIVE} h-11`}
            >
              Delete History
            </button>
          </div>

          <ErrorBanner message={historyError} onDismiss={() => setHistoryError("")} className="mt-3" />

          {isLoading ? (
            <div className="mt-3">
              <InlineSpinner label="Loading session history..." />
            </div>
          ) : status ? (
            <p className="mt-3 text-xs text-zinc-400">{status}</p>
          ) : null}
        </motion.div>

        <motion.div variants={panelIntroVariants} className={`${GLASS_PANEL} p-5`}>
          <h2 className="text-sm uppercase tracking-[0.18em] text-cyan-200/80">
            All-time analytics
          </h2>
          {overviewError ? (
            <ErrorBanner message={overviewError} onDismiss={() => setOverviewError("")} className="mt-3" />
          ) : isOverviewLoading ? (
            <div className="mt-3">
              <SkeletonGrid count={5} columns="sm:grid-cols-2 lg:grid-cols-5" />
            </div>
          ) : overview ? (
            <>
              <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
                {[
                  ["Total focus", fmtTime(Number(overview.total_focus_minutes || 0) * 60000)],
                  ["Average focus score", `${Number(overview.average_focus_score) || 0}%`],
                  ["Daily streak", `${Number(overview.current_daily_streak) || 0} days`],
                  ["Tamper incidents", Number(overview.tamper_incident_count) || 0],
                  ["Task completion", `${Number(overview.task_completion_rate) || 0}%`],
                ].map(([label, value]) => (
                  <div key={label} className="rounded-xl border border-white/10 bg-white/5 p-3">
                    <p className="text-xs text-zinc-400">{label}</p>
                    <p className="mt-1 text-lg font-semibold text-cyan-100">{value}</p>
                  </div>
                ))}
              </div>
              <div className="mt-5">
                <h3 className="mb-3 text-xs uppercase tracking-[0.16em] text-zinc-400">
                  Focus minutes · last 7 days
                </h3>
                {Array.isArray(overview.last_7_days) && overview.last_7_days.some(
                  (day) => Number(day.focus_minutes) > 0
                ) ? (
                  <div className="flex h-28 items-end gap-2">
                    {overview.last_7_days.map((day) => {
                      const focusMinutes = Number(day.focus_minutes);
                      const safeMinutes = Number.isFinite(focusMinutes) ? Math.max(0, focusMinutes) : 0;
                      const maxMinutes = Math.max(
                        1,
                        ...overview.last_7_days.map((item) => {
                          const minutes = Number(item.focus_minutes);
                          return Number.isFinite(minutes) ? Math.max(0, minutes) : 0;
                        })
                      );
                      return (
                        <div
                          key={day.date}
                          className="flex h-full flex-1 flex-col items-center justify-end gap-1"
                          title={`${day.date}: ${safeMinutes} focus minutes`}
                        >
                          <div
                            className="w-full rounded-t bg-cyan-300/70"
                            style={{ height: `${safeMinutes ? Math.max(4, (safeMinutes / maxMinutes) * 100) : 0}%` }}
                          />
                          <span className="text-[10px] text-zinc-400">{String(day.date).slice(5)}</span>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="text-sm text-zinc-400">No focus sessions in the last 7 days.</p>
                )}
              </div>
            </>
          ) : (
            <EmptyStateCard
              className="mt-3"
              title="No analytics yet"
              description="Complete your first focus session to generate trend analytics."
              actionLabel="Start Focus Session"
              onAction={() => navigate("/dashboard")}
            />
          )}
        </motion.div>

        <motion.div variants={panelIntroVariants} className={`${GLASS_PANEL} grid gap-2 p-5 md:grid-cols-4`}>
          <div className="rounded-xl border border-white/10 bg-white/5 p-3 text-center">
            <div className="text-2xl font-semibold text-cyan-100">{summary.total_sessions}</div>
            <div className="text-xs text-zinc-400">Total Sessions</div>
          </div>
          <div className="rounded-xl border border-white/10 bg-white/5 p-3 text-center">
            <div className="text-2xl font-semibold text-cyan-100">{Math.round(summary.avg_focus_rate)}%</div>
            <div className="text-xs text-zinc-400">Avg Focus Rate</div>
          </div>
          <div className="rounded-xl border border-white/10 bg-white/5 p-3 text-center">
            <div className="text-2xl font-semibold text-cyan-100">{fmtTime(summary.total_focus_ms)}</div>
            <div className="text-xs text-zinc-400">Total Focus</div>
          </div>
          <div className="rounded-xl border border-white/10 bg-white/5 p-3 text-center">
            <div className="text-2xl font-semibold text-cyan-100">{summary.total_distractions}</div>
            <div className="text-xs text-zinc-400">Total Distractions</div>
          </div>
        </motion.div>

        <motion.div variants={panelIntroVariants} className={`${GLASS_PANEL} overflow-hidden p-0`}>
          {isLoading ? (
            <div className="p-5">
              <SkeletonGrid count={4} columns="grid-cols-1" />
            </div>
          ) : sessions.length === 0 ? (
            <div className="p-5">
              <EmptyStateCard
                title="No focus sessions found"
                description={fromDate || toDate ? "No sessions match your selected date range." : "Start a focus session on the Dashboard to record your first sprint."}
                actionLabel="Start Focus Session"
                onAction={() => navigate("/dashboard")}
              />
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="min-w-full text-sm">
                <thead className="bg-white/5 text-zinc-300">
                  <tr>
                    <th className="px-4 py-3 text-left">Ended At</th>
                    <th className="px-4 py-3 text-left">Session</th>
                    <th className="px-4 py-3 text-left">Focus</th>
                    <th className="px-4 py-3 text-left">Focus Rate</th>
                    <th className="px-4 py-3 text-left">Distractions</th>
                    <th className="px-4 py-3 text-left">Details</th>
                  </tr>
                </thead>
                <tbody>
                  {sessions.map((session) => {
                    const rawRate = Number(session.focus_rate || 0);
                    const rate = Number.isFinite(rawRate) ? Math.round(rawRate) : 0;
                    return (
                      <tr key={String(session.id)} className="border-t border-white/10">
                        <td className="px-4 py-3 text-zinc-200">{new Date(session.ended_at).toLocaleString()}</td>
                        <td className="px-4 py-3 text-zinc-300">{fmtTime(session.session_ms)}</td>
                        <td className="px-4 py-3 text-zinc-300">{fmtTime(session.focus_ms)}</td>
                        <td className={`px-4 py-3 font-medium ${rateClass(rate)}`}>{rate}%</td>
                        <td className="px-4 py-3 text-zinc-300">{Number(session.distraction_count || 0)}</td>
                        <td className="px-4 py-3">
                          <button
                            type="button"
                            onClick={() => setSelectedSession(session)}
                            className="rounded-lg border border-cyan-300/30 bg-cyan-300/10 px-3 py-1 text-xs text-cyan-100 hover:bg-cyan-300/20"
                          >
                            View summary
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </motion.div>
      </motion.div>
      {selectedSession ? (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-black/70"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setSelectedSession(null);
          }}
        >
          <aside
            role="dialog"
            aria-modal="true"
            aria-labelledby="history-summary-title"
            className="h-full w-full max-w-xl overflow-y-auto border-l border-white/10 bg-[#111115] p-6 text-zinc-100 shadow-2xl"
          >
            <div className="flex items-start justify-between gap-4">
              <div>
                <p className="text-xs uppercase tracking-[0.2em] text-cyan-300/80">Session detail</p>
                <h2 id="history-summary-title" className="mt-1 text-xl font-semibold text-cyan-100">
                  Focus summary
                </h2>
                <p className="mt-1 text-xs text-zinc-400">
                  {selectedSession.ended_at
                    ? new Date(selectedSession.ended_at).toLocaleString()
                    : "Session"}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setSelectedSession(null)}
                className="rounded-lg border border-white/20 px-3 py-1 text-sm text-zinc-300 hover:bg-white/10"
              >
                Close
              </button>
            </div>
            {summaryStatus ? (
              <p className="mt-5 text-sm text-zinc-400">{summaryStatus}</p>
            ) : null}
            {sessionSummary ? (
              <>
                <div className="mt-5 flex items-center gap-3">
                  <span className="text-sm text-zinc-400">Focus grade</span>
                  <span className="rounded-full border border-cyan-300/40 bg-cyan-300/10 px-3 py-1 text-lg font-semibold text-cyan-100">
                    {sessionSummary.focus_grade}
                  </span>
                  <span className="text-sm text-zinc-300">
                    {Number(sessionSummary.focus_score || 0).toFixed(1)}%
                  </span>
                </div>
                <p className="mt-4 whitespace-pre-line text-sm leading-6 text-zinc-300">
                  {sessionSummary.summary_text}
                </p>
                <h3 className="mt-6 text-sm font-semibold text-cyan-100">Next-session actions</h3>
                <ul className="mt-2 list-inside list-disc space-y-2 text-sm text-zinc-300">
                  {(sessionSummary.action_items || []).map((item, index) => (
                    <li key={`${index}-${item}`}>{item}</li>
                  ))}
                </ul>
              </>
            ) : null}
          </aside>
        </div>
      ) : null}
    </section>
  );
}
