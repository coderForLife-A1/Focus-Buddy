import { useCallback, useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import { useLocation, useNavigate } from "react-router-dom";
import { apiFetch } from "../lib/api";
import {
  HELP_CHEAT_SHEET,
  evaluateCommandGuardrails,
  formatApiError,
  formatNetworkError,
  parseCipherCommand,
} from "../lib/cipherCommands";
import {
  BTN_PRIMARY,
  BTN_SECONDARY,
  GLASS_PANEL,
  PAGE_SHELL_STYLE,
  SEMANTIC_STATUS_STYLES,
} from "../lib/uiTheme";
import CommandBar from "./CommandBar";
import FocusSessionMonitor from "./FocusSessionMonitor";
import TextScramble from "./TextScramble";
import { EmptyStateCard, ErrorBanner, SkeletonGrid } from "./UiFeedback";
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

const COMMAND_BAR_SCAN_SESSION_KEY = "cipher-command-bar-scan-v1";

function formatTime(seconds) {
  const clamped = Math.max(0, seconds);
  const minutes = Math.floor(clamped / 60)
    .toString()
    .padStart(2, "0");
  const remainder = Math.floor(clamped % 60)
    .toString()
    .padStart(2, "0");
  return `${minutes}:${remainder}`;
}

function formatFocusMinutes(value) {
  const minutes = Number(value);
  if (!Number.isFinite(minutes) || minutes <= 0) return "0 min";
  const wholeMinutes = Math.round(minutes);
  const hours = Math.floor(wholeMinutes / 60);
  const remainder = wholeMinutes % 60;
  return hours ? `${hours}h ${remainder}m` : `${remainder} min`;
}

function parseFallbackTasks(payload) {
  if (Array.isArray(payload?.tasks)) {
    return payload.tasks;
  }
  if (Array.isArray(payload?.todos)) {
    return payload.todos;
  }
  if (Array.isArray(payload?.data?.tasks)) {
    return payload.data.tasks;
  }
  return [];
}

function getSpeechRecognitionCtor() {
  return window.SpeechRecognition || window.webkitSpeechRecognition || null;
}

function normalizeSpeech(text) {
  return String(text || "")
    .toLowerCase()
    .replace(/[^a-z0-9\s']/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function stripWakeWord(transcript) {
  const original = String(transcript || "").trim();
  const normalized = normalizeSpeech(original);
  const wakePhrase = "hey cipher";
  const wakeIndex = normalized.indexOf(wakePhrase);

  if (wakeIndex === -1) {
    return "";
  }

  return original.replace(/^[\s,.:;!?-]*hey\s+cipher[\s,.:;!?-]*/i, "").trim();
}

const LOG_ENTRY_STYLES = {
  command: {
    container: "border-cyan-400/25 bg-cyan-950/25 text-cyan-100",
    badge: "text-cyan-300",
    label: "CMD",
  },
  success: {
    container: SEMANTIC_STATUS_STYLES.success,
    badge: "text-emerald-300",
    label: "OK",
  },
  warning: {
    container: SEMANTIC_STATUS_STYLES.warning,
    badge: "text-amber-300",
    label: "WARN",
  },
  error: {
    container: SEMANTIC_STATUS_STYLES.error,
    badge: "text-rose-300",
    label: "ERR",
  },
  info: {
    container: SEMANTIC_STATUS_STYLES.info,
    badge: "text-sky-300",
    label: "INFO",
  },
};

export default function Dashboard() {
  useDocumentTitleScramble("Focus Buddy | Cipher Dashboard");
  const location = useLocation();
  const navigate = useNavigate();

  const [tasks, setTasks] = useState([]);
  const [isTasksLoading, setIsTasksLoading] = useState(true);
  const [tasksError, setTasksError] = useState("");
  const [overview, setOverview] = useState(null);
  const [isOverviewLoading, setIsOverviewLoading] = useState(true);
  const [overviewError, setOverviewError] = useState("");
  const [feed, setFeed] = useState([]);
  const [command, setCommand] = useState("");
  const [commandHistory, setCommandHistory] = useState([]);
  const [latestFeedback, setLatestFeedback] = useState(null);
  const [sessionState, setSessionState] = useState({
    state: "IDLE",
    isLive: false,
    busy: false,
    tamperReason: null,
  });
  const [durationMinutes, setDurationMinutes] = useState(25);
  const [remainingSeconds, setRemainingSeconds] = useState(25 * 60);
  const [isRunning, setIsRunning] = useState(false);
  const [isBusy, setIsBusy] = useState(false);
  const [commandBarMode, setCommandBarMode] = useState("idle");
  const [wakeWordStatus, setWakeWordStatus] = useState("Waiting for Hey Cipher");
  const [wakeWordSupported, setWakeWordSupported] = useState(true);
  const inputRef = useRef(null);
  const focusMonitorRef = useRef(null);
  const inFlightRef = useRef(false);
  const historyIndexRef = useRef(-1);
  const draftCommandRef = useRef("");
  const recognitionRef = useRef(null);
  const wakeWordActiveRef = useRef(false);
  const pendingVoiceCommandRef = useRef("");
  const restartRecognitionRef = useRef(null);
  const recognitionRunningRef = useRef(false);
  const userGestureArmedRef = useRef(false);
  const speechStartRef = useRef(() => { });
  const typingIntervalRef = useRef(null);
  const [canRunCommandBarScan, setCanRunCommandBarScan] = useState(false);
  const [runCommandBarScan, setRunCommandBarScan] = useState(false);

  useEffect(() => {
    setRemainingSeconds(durationMinutes * 60);
  }, [durationMinutes]);

  useEffect(() => {
    return () => {
      if (typingIntervalRef.current) {
        window.clearInterval(typingIntervalRef.current);
      }
    };
  }, []);

  useEffect(() => {
    try {
      const hasPlayed = window.sessionStorage.getItem(COMMAND_BAR_SCAN_SESSION_KEY) === "1";
      setCanRunCommandBarScan(!hasPlayed);
    } catch (_error) {
      setCanRunCommandBarScan(true);
    }
  }, []);

  useEffect(() => {
    if (!runCommandBarScan) {
      return undefined;
    }

    const timeout = window.setTimeout(() => {
      setRunCommandBarScan(false);
      setCanRunCommandBarScan(false);
      try {
        window.sessionStorage.setItem(COMMAND_BAR_SCAN_SESSION_KEY, "1");
      } catch (_error) {
        // Ignore session storage write failures.
      }
    }, 900);

    return () => window.clearTimeout(timeout);
  }, [runCommandBarScan]);

  useEffect(() => {
    if (!isRunning) {
      return undefined;
    }

    const interval = window.setInterval(() => {
      setRemainingSeconds((prev) => {
        if (prev <= 1) {
          window.clearInterval(interval);
          setIsRunning(false);
          setFeed((prevFeed) => [
            {
              id: crypto.randomUUID(),
              role: "cipher",
              text: "Focus sprint complete. Take a short break and stretch.",
              ts: new Date().toISOString(),
            },
            ...prevFeed,
          ]);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);

    return () => window.clearInterval(interval);
  }, [isRunning]);

  useEffect(() => {
    const onVisibilityChange = () => {
      if (document.hidden && isRunning) {
        setIsRunning(false);
        setFeed((prevFeed) => [
          {
            id: crypto.randomUUID(),
            role: "cipher",
            text: "Tab-Sentry: timer paused. Stay in this tab to keep your focus streak alive.",
            ts: new Date().toISOString(),
          },
          ...prevFeed,
        ]);
      }
    };

    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => document.removeEventListener("visibilitychange", onVisibilityChange);
  }, [isRunning]);

  useEffect(() => {
    let active = true;
    setIsOverviewLoading(true);

    apiFetch("/api/analytics/overview", { method: "GET" })
      .then(({ response, payload }) => {
        if (!response.ok) {
          throw new Error(payload?.detail || payload?.error || "Failed to load analytics");
        }
        if (active) {
          setOverview(payload);
          setOverviewError("");
        }
      })
      .catch((error) => {
        if (active) setOverviewError(error.message || "Failed to load analytics");
      })
      .finally(() => {
        if (active) setIsOverviewLoading(false);
      });

    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    const loadTasks = async () => {
      setIsTasksLoading(true);
      try {
        const { response, payload } = await apiFetch("/api/tasks", {
          method: "GET",
        });

        if (!response.ok) {
          throw new Error(payload?.error || "Failed to load tasks");
        }

        if (active) {
          setTasks(parseFallbackTasks(payload));
          setTasksError("");
        }
      } catch (err) {
        if (active) {
          setTasksError(err.message || "Failed to load tasks");
        }
      } finally {
        if (active) setIsTasksLoading(false);
      }
    };

    loadTasks();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    const SpeechRecognition = getSpeechRecognitionCtor();
    if (!SpeechRecognition) {
      setWakeWordSupported(false);
      setWakeWordStatus("Wake word unavailable in this browser");
      return undefined;
    }

    setWakeWordSupported(true);
    const recognition = new SpeechRecognition();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = "en-US";

    let shouldRestart = true;

    const startRecognition = () => {
      if (!shouldRestart || recognitionRunningRef.current) {
        return;
      }

      try {
        recognition.start();
      } catch (_error) {
        setWakeWordStatus("Microphone not ready. Click Enable Mic.");
      }
    };

    speechStartRef.current = startRecognition;

    recognition.onstart = () => {
      recognitionRunningRef.current = true;
      setWakeWordStatus(wakeWordActiveRef.current ? "Listening for command" : "Waiting for Hey Cipher");
    };

    recognition.onresult = (event) => {
      for (let index = event.resultIndex; index < event.results.length; index += 1) {
        const result = event.results[index];
        if (!result.isFinal) {
          continue;
        }

        const transcript = String(result[0]?.transcript || "").trim();
        if (!transcript) {
          continue;
        }

        if (!wakeWordActiveRef.current) {
          const voiceCommand = stripWakeWord(transcript);
          if (!normalizeSpeech(transcript).includes("hey cipher")) {
            continue;
          }

          wakeWordActiveRef.current = true;
          pendingVoiceCommandRef.current = voiceCommand;
          setWakeWordStatus("Hey Cipher heard. Listening.");
          setFeed((prevFeed) => [
            {
              id: crypto.randomUUID(),
              role: "cipher",
              text: "Wake word detected. Listening.",
              ts: new Date().toISOString(),
            },
            ...prevFeed,
          ]);

          if (voiceCommand) {
            setCommand(voiceCommand);
          }
          continue;
        }

        pendingVoiceCommandRef.current = [pendingVoiceCommandRef.current, transcript].filter(Boolean).join(" ").trim();
        if (pendingVoiceCommandRef.current) {
          setCommand(pendingVoiceCommandRef.current);
        }
      }
    };

    recognition.onend = () => {
      recognitionRunningRef.current = false;

      if (wakeWordActiveRef.current) {
        const voiceCommand = pendingVoiceCommandRef.current.trim();
        if (voiceCommand) {
          setCommand(voiceCommand);
          setWakeWordStatus("Voice captured. Press Dispatch to send.");
        } else {
          setWakeWordStatus("Wake detected, but no command captured.");
        }
        pendingVoiceCommandRef.current = "";
        wakeWordActiveRef.current = false;
      }

      if (!shouldRestart || !userGestureArmedRef.current) {
        return;
      }

      restartRecognitionRef.current = window.setTimeout(() => {
        startRecognition();
      }, 250);
    };

    recognition.onerror = (event) => {
      recognitionRunningRef.current = false;
      const code = String(event?.error || "unknown").toLowerCase();

      if (code === "not-allowed" || code === "service-not-allowed") {
        setWakeWordStatus("Microphone blocked. Click Enable Mic and allow access.");
        wakeWordActiveRef.current = false;
        pendingVoiceCommandRef.current = "";
        return;
      }

      if (code === "no-speech" || code === "aborted") {
        setWakeWordStatus("Listening paused. Waiting for Hey Cipher");
        return;
      }

      setWakeWordStatus(`Wake word error: ${String(event?.error || "unknown")}`);
    };

    recognitionRef.current = recognition;
    setWakeWordStatus("Click Enable Mic, then say Hey Cipher");

    const onUserGesture = () => {
      userGestureArmedRef.current = true;
      startRecognition();
    };

    window.addEventListener("pointerdown", onUserGesture, { once: true });

    return () => {
      shouldRestart = false;
      if (restartRecognitionRef.current) {
        window.clearTimeout(restartRecognitionRef.current);
      }
      window.removeEventListener("pointerdown", onUserGesture);
      try {
        recognition.stop();
      } catch (_error) {
        // Ignore shutdown errors.
      }
      recognitionRunningRef.current = false;
      recognitionRef.current = null;
    };
  }, []);

  const appendLog = useCallback((type, text, role = "cipher") => {
    const entry = {
      id: crypto.randomUUID(),
      role,
      type,
      text: String(text || ""),
      ts: new Date().toISOString(),
    };
    setFeed((prevFeed) => [entry, ...prevFeed]);
    if (type !== "command") {
      setLatestFeedback({ type, text: entry.text.split("\n")[0] });
    }
    return entry.id;
  }, []);

  const clearLog = useCallback(() => {
    setFeed([]);
    setLatestFeedback(null);
  }, []);

  const submitCipherCommand = async (rawCommand) => {
    if (inFlightRef.current || isBusy) {
      return;
    }

    const trimmed = String(rawCommand || "").trim();
    const parsed = parseCipherCommand(trimmed);
    if (parsed.kind === "EMPTY") {
      return;
    }

    setCommandHistory((prev) => {
      if (prev[prev.length - 1] === trimmed) return prev;
      return [...prev.slice(-49), trimmed];
    });
    historyIndexRef.current = -1;
    draftCommandRef.current = "";
    setCommand("");

    if (parsed.kind === "LOCAL" && parsed.action === "CLEAR") {
      clearLog();
      window.setTimeout(() => inputRef.current?.focus(), 0);
      return;
    }

    appendLog("command", trimmed, "you");

    if (!parsed.ok) {
      appendLog("error", parsed.error, "system");
      window.setTimeout(() => inputRef.current?.focus(), 0);
      return;
    }

    if (parsed.kind === "LOCAL" && parsed.action === "HELP") {
      appendLog("info", HELP_CHEAT_SHEET, "system");
      window.setTimeout(() => inputRef.current?.focus(), 0);
      return;
    }

    const liveSession = focusMonitorRef.current?.getState?.() || sessionState;
    const guardrail = evaluateCommandGuardrails(parsed, {
      cvState: liveSession.state,
      cvIsLive: liveSession.isLive,
      cvBusy: liveSession.busy,
      tamperReason: liveSession.tamperReason,
      timerRunning: isRunning,
      remainingSeconds,
    });

    if (!guardrail.allowed) {
      appendLog(guardrail.type || "warning", guardrail.message, "system");
      window.setTimeout(() => inputRef.current?.focus(), 0);
      return;
    }

    inFlightRef.current = true;
    setIsBusy(true);
    setCommandBarMode("thinking");

    const streamReplyToFeed = (text, type = "success") =>
      new Promise((resolve) => {
        const content = String(text || "Cipher returned no response.");
        const entryId = crypto.randomUUID();

        setFeed((prevFeed) => [
          {
            id: entryId,
            role: "cipher",
            type,
            text: "",
            ts: new Date().toISOString(),
          },
          ...prevFeed,
        ]);
        setLatestFeedback({ type, text: content.split("\n")[0] });

        let cursor = 0;
        const step = Math.max(1, Math.ceil(content.length / 48));
        setCommandBarMode("speaking");

        typingIntervalRef.current = window.setInterval(() => {
          cursor += step;
          const frame = content.slice(0, cursor);

          setFeed((prevFeed) =>
            prevFeed.map((entry) => (entry.id === entryId ? { ...entry, text: frame } : entry))
          );

          if (cursor >= content.length) {
            if (typingIntervalRef.current) {
              window.clearInterval(typingIntervalRef.current);
              typingIntervalRef.current = null;
            }
            setCommandBarMode("idle");
            resolve();
          }
        }, 24);
      });

    try {
      if (parsed.action === "TIMER_START") {
        setDurationMinutes(parsed.minutes);
        setRemainingSeconds(parsed.minutes * 60);
        setIsRunning(true);
        appendLog("success", `Focus timer started for ${parsed.minutes} minutes.`, "system");
        return;
      }

      if (parsed.action === "TIMER_PAUSE") {
        setIsRunning(false);
        appendLog("info", "Focus timer paused.", "system");
        return;
      }

      if (parsed.action === "TIMER_RESUME") {
        setIsRunning(true);
        appendLog("success", "Focus timer resumed.", "system");
        return;
      }

      if (parsed.action === "TIMER_RESET") {
        setIsRunning(false);
        setRemainingSeconds(durationMinutes * 60);
        appendLog("info", `Focus timer reset to ${durationMinutes}:00.`, "system");
        return;
      }

      if (parsed.action === "SESSION_START") {
        if (!focusMonitorRef.current?.startSession) {
          appendLog("error", "Focus monitor is not mounted.", "system");
          return;
        }
        await focusMonitorRef.current.startSession(parsed.taskId ?? undefined);
        const updated = focusMonitorRef.current.getState?.();
        if (updated?.isLive) {
          appendLog(
            "success",
            `Authenticated focus session started (${updated.state})${parsed.taskId ? ` for task #${parsed.taskId}` : ""}.`,
            "system"
          );
        } else {
          appendLog("warning", "Focus session did not start. Check camera permissions or monitor alerts.", "system");
        }
        return;
      }

      if (parsed.action === "SESSION_END") {
        if (liveSession.isLive || liveSession.state === "ACTIVE" || liveSession.state === "CALIBRATING") {
          await focusMonitorRef.current?.completeSession?.();
          appendLog("success", "Authenticated focus session completed.", "system");
        } else {
          setIsRunning(false);
          setRemainingSeconds(durationMinutes * 60);
          appendLog("success", "Focus timer completed and reset.", "system");
        }
        return;
      }

      if (parsed.action === "TASK_LIST") {
        const { response, payload } = await apiFetch("/api/tasks", {
          method: "GET",
          skipAuthRedirect: true,
        });
        if (!response.ok) {
          appendLog("error", formatApiError(response.status, payload, "Unable to list tasks."), "system");
          return;
        }
        const loaded = parseFallbackTasks(payload);
        setTasks(loaded);
        if (loaded.length === 0) {
          appendLog("info", "No tasks found. Add one with: task add <title>", "system");
        } else {
          const lines = loaded.slice(0, 8).map((t) => {
            const done = t.status === "completed" || t.isDone;
            return `  #${t.id} [${done ? "DONE" : "OPEN"}] ${t.title}`;
          });
          const extra = loaded.length > 8 ? `\n  ...and ${loaded.length - 8} more` : "";
          appendLog("info", `Synced ${loaded.length} task(s):\n${lines.join("\n")}${extra}`, "system");
        }
        return;
      }

      if (parsed.action === "TASK_ADD") {
        const { response, payload } = await apiFetch("/api/tasks", {
          method: "POST",
          skipAuthRedirect: true,
          body: JSON.stringify({ title: parsed.title }),
        });
        if (!response.ok) {
          appendLog("error", formatApiError(response.status, payload, "Unable to create task."), "system");
          return;
        }
        const created = payload?.task;
        if (created) {
          setTasks((prev) => [created, ...prev]);
          appendLog("success", `Created task #${created.id}: "${created.title}"`, "system");
        } else {
          appendLog("success", `Created task: "${parsed.title}"`, "system");
        }
        return;
      }

      if (parsed.action === "TASK_DONE") {
        const { response, payload } = await apiFetch(`/api/tasks/${parsed.taskId}`, {
          method: "PATCH",
          skipAuthRedirect: true,
          body: JSON.stringify({ status: "completed" }),
        });
        if (!response.ok) {
          appendLog("error", formatApiError(response.status, payload, `Unable to complete task #${parsed.taskId}.`), "system");
          return;
        }
        const updatedTask = payload?.task;
        setTasks((prev) =>
          prev.map((item) => (item.id === parsed.taskId ? updatedTask || { ...item, status: "completed", isDone: true } : item))
        );
        appendLog("success", `Completed task #${parsed.taskId}.`, "system");
        return;
      }

      if (parsed.action === "TASK_DELETE") {
        const { response, payload } = await apiFetch(`/api/tasks/${parsed.taskId}`, {
          method: "DELETE",
          skipAuthRedirect: true,
        });
        if (!response.ok) {
          appendLog("error", formatApiError(response.status, payload, `Unable to delete task #${parsed.taskId}.`), "system");
          return;
        }
        setTasks((prev) => prev.filter((item) => item.id !== parsed.taskId));
        appendLog("success", `Deleted task #${parsed.taskId}.`, "system");
        return;
      }

      // AI commands (SUMMARIZE, HUMANIZE, ASK)
      const messageForApi =
        parsed.action === "SUMMARIZE"
          ? `summarize: ${parsed.text}`
          : parsed.action === "HUMANIZE"
            ? `humanize: ${parsed.text}`
            : parsed.text;

      const { response, payload } = await apiFetch("/api/cipher", {
        method: "POST",
        skipAuthRedirect: true,
        body: JSON.stringify({
          message: messageForApi,
          text: parsed.text,
          timerMinutes: durationMinutes,
        }),
      });

      if (!response.ok) {
        appendLog("error", formatApiError(response.status, payload, "Cipher request failed."), "cipher");
        return;
      }

      const fallbackTasks = parseFallbackTasks(payload);
      if (fallbackTasks.length > 0) {
        setTasks(fallbackTasks);
      }

      const replyType = payload?.warning ? "warning" : "success";
      await streamReplyToFeed(payload?.reply, replyType);
    } catch (err) {
      appendLog("error", formatNetworkError(err), "system");
    } finally {
      inFlightRef.current = false;
      setCommandBarMode("idle");
      setIsBusy(false);
      window.setTimeout(() => inputRef.current?.focus(), 0);
    }
  };

  const onCommandSubmit = async (event) => {
    event.preventDefault();
    if (inFlightRef.current || isBusy) {
      return;
    }
    await submitCipherCommand(command);
  };

  const handleCommandKeyDown = (event) => {
    if (event.key === "ArrowUp") {
      if (commandHistory.length === 0) return;
      event.preventDefault();
      if (historyIndexRef.current === -1) {
        draftCommandRef.current = command;
        historyIndexRef.current = commandHistory.length - 1;
      } else if (historyIndexRef.current > 0) {
        historyIndexRef.current -= 1;
      }
      setCommand(commandHistory[historyIndexRef.current]);
      return;
    }

    if (event.key === "ArrowDown") {
      if (historyIndexRef.current === -1) return;
      event.preventDefault();
      if (historyIndexRef.current < commandHistory.length - 1) {
        historyIndexRef.current += 1;
        setCommand(commandHistory[historyIndexRef.current]);
      } else {
        historyIndexRef.current = -1;
        setCommand(draftCommandRef.current);
      }
    }
  };

  const progressPct = ((durationMinutes * 60 - remainingSeconds) / Math.max(1, durationMinutes * 60)) * 100;

  const handleCommandBarIntroComplete = () => {
    if (!canRunCommandBarScan || runCommandBarScan) {
      return;
    }
    setRunCommandBarScan(true);
  };

  const handleWakeWordRetry = () => {
    userGestureArmedRef.current = true;
    speechStartRef.current();
  };

  return (
    <div
      className="min-h-screen w-full px-4 pb-28 pt-6 text-zinc-100 md:px-8"
      style={PAGE_SHELL_STYLE}
    >
      <motion.div
        className="mx-auto grid w-full max-w-7xl grid-cols-1 gap-4 md:grid-cols-12"
        variants={panelStaggerVariants}
        initial="hidden"
        animate="visible"
      >
        <motion.section
          variants={panelIntroVariants}
          className={`${GLASS_PANEL} p-5 md:col-span-12`}
        >
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h2 className="text-sm uppercase tracking-[0.22em] text-cyan-200/80">
                Focus Analytics
              </h2>
              <p className="mt-1 text-xs text-zinc-400">
                Persistent activity from your sessions and tasks.
              </p>
            </div>
            {overviewError ? (
              <ErrorBanner
                message={overviewError}
                onDismiss={() => setOverviewError("")}
                className="w-full sm:w-auto"
              />
            ) : null}
          </div>
          {isOverviewLoading ? (
            <div className="mt-4">
              <SkeletonGrid count={5} columns="sm:grid-cols-2 lg:grid-cols-5" />
            </div>
          ) : overview ? (
            <>
              <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
                {[
                  ["Total focus", formatFocusMinutes(overview.total_focus_minutes)],
                  ["Average focus score", `${Number(overview.average_focus_score) || 0}%`],
                  ["Daily streak", `${Number(overview.current_daily_streak) || 0} days`],
                  ["Tamper incidents", Number(overview.tamper_incident_count) || 0],
                  ["Tasks completed", `${Number(overview.task_completion_rate) || 0}%`],
                ].map(([label, value]) => (
                  <div key={label} className="rounded-xl border border-white/10 bg-white/5 p-3">
                    <p className="text-xs text-zinc-400">{label}</p>
                    <p className="mt-1 text-xl font-semibold text-cyan-100">{value}</p>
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
                  <div className="flex h-32 items-end gap-2">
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
                          <span className="text-[10px] text-zinc-400">
                            {String(day.date).slice(5)}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="text-sm text-zinc-400">No focus sessions in the last 7 days.</p>
                )}
              </div>
            </>
          ) : overviewError ? null : (
            <EmptyStateCard
              className="mt-4"
              title="No focus analytics yet"
              description="Complete a focus session to unlock your focus score, streak, and 7-day trend."
              actionLabel="Start Focus Session"
              onAction={() => focusMonitorRef.current?.startSession?.()}
            />
          )}
        </motion.section>

        <motion.section variants={panelIntroVariants} className={`${GLASS_PANEL} p-5 md:col-span-3`}>
          <h2 className="mb-3 text-sm uppercase tracking-[0.22em] text-cyan-200/80">
            <TextScramble text="LOCAL TASKS" />
          </h2>
          {tasksError ? (
            <ErrorBanner message={tasksError} onDismiss={() => setTasksError("")} className="mb-3" />
          ) : null}
          <div className="space-y-2 overflow-y-auto pr-1" style={{ maxHeight: "68vh" }}>
            {isTasksLoading ? (
              <SkeletonGrid count={3} columns="grid-cols-1" />
            ) : tasks.length === 0 ? (
              <EmptyStateCard
                title="No tasks yet"
                description="Create your first task to organize focus sprints."
                actionLabel="Create First Task"
                onAction={() => navigate("/todo")}
              />
            ) : (
              tasks.map((task) => (
                <div
                  key={task.id}
                  className="rounded-2xl border border-white/10 bg-white/5 px-3 py-2 text-sm text-zinc-100"
                >
                  <div className="flex items-center justify-between gap-2">
                    <p className={task.status === "completed" || task.isDone ? "text-zinc-500 line-through" : "text-zinc-100"}>
                      <TextScramble text={task.title} />
                    </p>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[11px] ${task.status === "completed" || task.isDone ? "bg-zinc-700 text-zinc-300" : "bg-cyan-400/20 text-cyan-200"
                        }`}
                    >
                      <TextScramble text={task.status === "completed" || task.isDone ? "DONE" : "OPEN"} />
                    </span>
                  </div>
                  {task.due_date || task.dueDate ? (
                    <p className="mt-1 text-xs text-zinc-400">
                      <TextScramble text={`DUE ${task.due_date || task.dueDate}`} />
                    </p>
                  ) : null}
                </div>
              ))
            )}
          </div>
        </motion.section>

        <motion.section variants={panelIntroVariants} className={`${GLASS_PANEL} p-6 md:col-span-6`}>
          <h2 className="mb-4 text-center text-sm uppercase tracking-[0.22em] text-cyan-200/80">
            <TextScramble text="FOCUS CORE" />
          </h2>
          <div className="flex flex-col items-center justify-center">
            <div
              className="relative grid h-72 w-72 place-items-center rounded-full border border-cyan-300/35"
              style={{
                boxShadow:
                  "0 0 28px rgba(0,255,255,0.35), inset 0 0 42px rgba(0,255,255,0.18), 0 0 110px rgba(0,255,255,0.25)",
                background:
                  "radial-gradient(circle at 30% 20%, rgba(0,255,255,0.16), rgba(255,255,255,0.02) 45%, rgba(0,0,0,0.35) 100%)",
              }}
            >
              <div
                className="absolute left-0 top-0 h-full rounded-full border-4 border-cyan-300/80"
                style={{
                  width: `${Math.max(0, Math.min(100, progressPct))}%`,
                  borderRight: "none",
                  borderTopLeftRadius: "999px",
                  borderBottomLeftRadius: "999px",
                  boxShadow: "0 0 20px rgba(0,255,255,0.55)",
                }}
              />
              <div className="relative z-10 text-center">
                <p className="font-mono text-6xl tracking-wider text-cyan-100">
                  <TextScramble text={formatTime(remainingSeconds)} />
                </p>
                <p className="mt-2 text-xs uppercase tracking-[0.28em] text-zinc-400">
                  <TextScramble text={isRunning ? "IN SESSION" : "PAUSED"} />
                </p>
              </div>
            </div>

            <div className="mt-6 flex items-center gap-3">
              <button
                type="button"
                onClick={() => setIsRunning((prev) => !prev)}
                className={BTN_PRIMARY}
              >
                <TextScramble text={isRunning ? "PAUSE" : "START"} />
              </button>
              <button
                type="button"
                onClick={() => {
                  setIsRunning(false);
                  setRemainingSeconds(durationMinutes * 60);
                }}
                className={BTN_SECONDARY}
              >
                <TextScramble text="RESET" />
              </button>
            </div>
          </div>
        </motion.section>

        <motion.section variants={panelIntroVariants} className={`${GLASS_PANEL} p-5 md:col-span-3`}>
          <div className="mb-3 flex items-center justify-between gap-2">
            <h2 className="text-sm uppercase tracking-[0.22em] text-cyan-200/80">
              <TextScramble text="CIPHER INTELLIGENCE" />
            </h2>
            {feed.length > 0 ? (
              <button
                type="button"
                onClick={clearLog}
                className="rounded-lg border border-white/15 bg-white/5 px-2 py-0.5 text-[10px] uppercase tracking-wider text-zinc-300 hover:bg-white/10"
              >
                Clear
              </button>
            ) : null}
          </div>
          <div
            role="log"
            aria-live="polite"
            aria-label="Cipher command output log"
            className="space-y-2 overflow-y-auto pr-1"
            style={{ maxHeight: "68vh" }}
          >
            {feed.length === 0 ? (
              <p className="font-mono text-xs text-zinc-400">
                Ready. Type &quot;help&quot; in the command bar for available commands.
              </p>
            ) : (
              feed.map((entry) => {
                const style = LOG_ENTRY_STYLES[entry.type] || LOG_ENTRY_STYLES.info;
                return (
                  <article
                    key={entry.id}
                    data-log-type={entry.type || "info"}
                    className={`rounded-2xl border px-3 py-2 font-mono text-xs ${style.container}`}
                  >
                    <p className={`mb-1 text-[10px] font-semibold uppercase tracking-[0.16em] ${style.badge}`}>
                      {entry.type === "command" ? "> YOU" : `${style.label} · ${String(entry.role || "cipher").toUpperCase()}`}
                    </p>
                    <p className="whitespace-pre-wrap break-words leading-relaxed">{entry.text}</p>
                  </article>
                );
              })
            )}
          </div>
        </motion.section>
      </motion.div>

      <FocusSessionMonitor
        ref={focusMonitorRef}
        taskId={location.state?.focusTaskId ?? null}
        autoStartTask={Boolean(location.state?.focusTaskId)}
        onSessionStateChange={setSessionState}
      />

      <CommandBar
        command={command}
        onCommandChange={(event) => {
          historyIndexRef.current = -1;
          setCommand(event.target.value);
        }}
        onKeyDown={handleCommandKeyDown}
        onSubmit={onCommandSubmit}
        isBusy={isBusy}
        mode={commandBarMode}
        wakeWordStatus={wakeWordStatus}
        wakeWordSupported={wakeWordSupported}
        inputRef={inputRef}
        canRunCommandBarScan={canRunCommandBarScan}
        runCommandBarScan={runCommandBarScan}
        onIntroComplete={handleCommandBarIntroComplete}
        onWakeWordRetry={handleWakeWordRetry}
        latestFeedback={latestFeedback}
      />
    </div>
  );
}
