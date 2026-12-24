const MIN_TIMER_MINUTES = 1;
const MAX_TIMER_MINUTES = 240;
const MIN_TASK_TITLE_LENGTH = 2;
const MAX_TASK_TITLE_LENGTH = 120;
const MIN_AI_TEXT_LENGTH = 5;

export const HELP_CHEAT_SHEET = [
  "Available Cipher Commands:",
  "  help                       Show this command reference",
  "  clear                      Clear the terminal output log",
  "  timer <1-240>              Start focus countdown timer (minutes)",
  "  pause | resume | reset     Control the active focus timer",
  "  session start [taskId]     Start authenticated CV focus session",
  "  session end | complete     Complete active focus session/timer",
  "  tasks                      List synced tasks",
  "  task add <title>           Create a new task (preserves casing)",
  "  task done <id>             Mark task as completed",
  "  task delete <id>           Delete a task by ID",
  "  summarize <text>           Summarize text via Cipher AI",
  "  humanize <text>            Rewrite text naturally via Cipher AI",
  "  ask <prompt>               Ask Cipher AI a question",
].join("\n");

function parsePositiveInt(raw) {
  if (!/^\d+$/.test(String(raw || "").trim())) {
    return null;
  }
  const value = Number.parseInt(raw, 10);
  return Number.isSafeInteger(value) && value > 0 ? value : null;
}

function parseTimerMinutes(raw) {
  const cleaned = String(raw || "").trim().replace(/\s*(?:min|mins|minute|minutes|m)$/i, "");
  if (!/^-?\d+$/.test(cleaned)) {
    return { ok: false, error: `Invalid duration "${raw}". Enter a whole number between ${MIN_TIMER_MINUTES} and ${MAX_TIMER_MINUTES} minutes.` };
  }
  const minutes = Number.parseInt(cleaned, 10);
  if (minutes < MIN_TIMER_MINUTES || minutes > MAX_TIMER_MINUTES) {
    return { ok: false, error: `Duration must be between ${MIN_TIMER_MINUTES} and ${MAX_TIMER_MINUTES} minutes (got ${minutes}).` };
  }
  return { ok: true, minutes };
}

function splitFirstToken(text) {
  const match = text.match(/^(\S+)(?:\s+([\s\S]*))?$/);
  if (!match) {
    return { head: "", rest: "" };
  }
  return {
    head: match[1],
    rest: (match[2] || "").trim(),
  };
}

/**
 * Deterministically parse and validate a raw Cipher Command Bar input.
 * Preserves original argument casing while normalizing command verbs.
 */
export function parseCipherCommand(rawInput) {
  const trimmed = String(rawInput ?? "").trim();
  if (!trimmed) {
    return { ok: true, kind: "EMPTY" };
  }

  const { head, rest } = splitFirstToken(trimmed);
  const verb = head.toLowerCase();

  // Built-in local commands
  if (verb === "help" || verb === "?" || verb === "/help") {
    return { ok: true, kind: "LOCAL", action: "HELP", normalized: "help" };
  }
  if (verb === "clear" || verb === "cls" || verb === "/clear") {
    return { ok: true, kind: "LOCAL", action: "CLEAR", normalized: "clear" };
  }

  // Timer controls
  if (verb === "timer" || verb === "pomodoro") {
    if (!rest) {
      return { ok: false, error: `Missing duration. Usage: timer <${MIN_TIMER_MINUTES}-${MAX_TIMER_MINUTES}> (minutes).` };
    }
    const parsed = parseTimerMinutes(rest);
    if (!parsed.ok) return parsed;
    return { ok: true, kind: "TIMER", action: "TIMER_START", minutes: parsed.minutes, normalized: `timer ${parsed.minutes}` };
  }

  if (verb === "pause" || verb === "stop") {
    const sub = rest.toLowerCase();
    if (sub && sub !== "timer" && sub !== "session") {
      return { ok: false, error: `Unexpected argument "${rest}" for "${verb}". Usage: ${verb}` };
    }
    return { ok: true, kind: "TIMER", action: "TIMER_PAUSE", normalized: verb };
  }

  if (verb === "resume") {
    const sub = rest.toLowerCase();
    if (sub && sub !== "timer") {
      return { ok: false, error: `Unexpected argument "${rest}" for "resume". Usage: resume` };
    }
    return { ok: true, kind: "TIMER", action: "TIMER_RESUME", normalized: "resume" };
  }

  if (verb === "reset") {
    const sub = rest.toLowerCase();
    if (sub && sub !== "timer") {
      return { ok: false, error: `Unexpected argument "${rest}" for "reset". Usage: reset` };
    }
    return { ok: true, kind: "TIMER", action: "TIMER_RESET", normalized: "reset" };
  }

  if (verb === "complete" || verb === "finish") {
    const sub = rest.toLowerCase();
    if (sub && sub !== "session") {
      return { ok: false, error: `Unexpected argument "${rest}" for "${verb}". Usage: ${verb}` };
    }
    return { ok: true, kind: "SESSION", action: "SESSION_END", normalized: "session end" };
  }

  // Natural "start ..." aliases
  if (verb === "start") {
    if (!rest) {
      return { ok: false, error: 'Specify what to start: "timer <1-240>" or "session start [taskId]".' };
    }
    const { head: subHead, rest: subRest } = splitFirstToken(rest);
    const sub = subHead.toLowerCase();

    if (sub === "timer") {
      if (!subRest) {
        return { ok: false, error: `Missing duration. Usage: start timer <${MIN_TIMER_MINUTES}-${MAX_TIMER_MINUTES}>.` };
      }
      const parsed = parseTimerMinutes(subRest);
      if (!parsed.ok) return parsed;
      return { ok: true, kind: "TIMER", action: "TIMER_START", minutes: parsed.minutes, normalized: `timer ${parsed.minutes}` };
    }

    if (sub === "session" || sub === "focus") {
      if (!subRest) {
        return { ok: true, kind: "SESSION", action: "SESSION_START", taskId: null, normalized: "session start" };
      }
      const taskId = parsePositiveInt(subRest);
      if (!taskId) {
        return { ok: false, error: `Invalid task ID "${subRest}". Usage: session start [taskId].` };
      }
      return { ok: true, kind: "SESSION", action: "SESSION_START", taskId, normalized: `session start ${taskId}` };
    }

    // e.g. "start 50 min timer" or "start 25m" or "start 25"
    const timerMatch = rest.match(/^(-?\d+)\s*(?:min|mins|minute|minutes|m)?(?:\s+timer)?$/i);
    if (timerMatch) {
      const parsed = parseTimerMinutes(timerMatch[1]);
      if (!parsed.ok) return parsed;
      return { ok: true, kind: "TIMER", action: "TIMER_START", minutes: parsed.minutes, normalized: `timer ${parsed.minutes}` };
    }

    return { ok: false, error: `Invalid target "${rest}" for "start". Use "timer <1-240>" or "session start [taskId]".` };
  }

  // "end session"
  if (verb === "end") {
    if (rest.toLowerCase() === "session") {
      return { ok: true, kind: "SESSION", action: "SESSION_END", normalized: "session end" };
    }
    return { ok: false, error: 'Usage: "session end" or "end session".' };
  }

  // "session <start|end>"
  if (verb === "session") {
    if (!rest) {
      return { ok: false, error: 'Missing session subcommand. Use "session start [taskId]" or "session end".' };
    }
    const { head: subHead, rest: subRest } = splitFirstToken(rest);
    const sub = subHead.toLowerCase();

    if (sub === "start") {
      if (!subRest) {
        return { ok: true, kind: "SESSION", action: "SESSION_START", taskId: null, normalized: "session start" };
      }
      const taskId = parsePositiveInt(subRest);
      if (!taskId) {
        return { ok: false, error: `Invalid task ID "${subRest}". Usage: session start [taskId].` };
      }
      return { ok: true, kind: "SESSION", action: "SESSION_START", taskId, normalized: `session start ${taskId}` };
    }

    if (sub === "end" || sub === "stop" || sub === "complete") {
      if (subRest) {
        return { ok: false, error: `Unexpected argument "${subRest}". Usage: session end` };
      }
      return { ok: true, kind: "SESSION", action: "SESSION_END", normalized: "session end" };
    }

    return { ok: false, error: `Unknown session subcommand: "${subHead}". Use "session start" or "session end".` };
  }

  // Task commands
  if (verb === "tasks" || verb === "ls") {
    if (rest && verb === "tasks") {
      return { ok: false, error: `Unexpected argument "${rest}". Usage: tasks` };
    }
    if (verb === "ls" && rest && rest.toLowerCase() !== "tasks") {
      return { ok: false, error: `Unexpected argument "${rest}". Usage: tasks` };
    }
    return { ok: true, kind: "TASK", action: "TASK_LIST", normalized: "tasks" };
  }

  if (verb === "list") {
    if (rest.toLowerCase() === "tasks") {
      return { ok: true, kind: "TASK", action: "TASK_LIST", normalized: "tasks" };
    }
    return { ok: false, error: 'Unknown list target. Use "tasks" or "list tasks".' };
  }

  if (verb === "todo") {
    if (!rest) {
      return { ok: false, error: "Missing task title. Usage: todo <title>" };
    }
    if (rest.length < MIN_TASK_TITLE_LENGTH) {
      return { ok: false, error: `Task title must be at least ${MIN_TASK_TITLE_LENGTH} characters.` };
    }
    if (rest.length > MAX_TASK_TITLE_LENGTH) {
      return { ok: false, error: `Task title must be ${MAX_TASK_TITLE_LENGTH} characters or fewer.` };
    }
    return { ok: true, kind: "TASK", action: "TASK_ADD", title: rest, normalized: `task add ${rest}` };
  }

  if (verb === "done") {
    if (!rest) {
      return { ok: false, error: "Missing task ID. Usage: done <id>" };
    }
    const taskId = parsePositiveInt(rest);
    if (!taskId) {
      return { ok: false, error: `Invalid task ID "${rest}". Provide a positive integer task ID.` };
    }
    return { ok: true, kind: "TASK", action: "TASK_DONE", taskId, normalized: `task done ${taskId}` };
  }

  if (verb === "add" || verb === "delete" || verb === "rm") {
    const { head: subHead, rest: subRest } = splitFirstToken(rest);
    if (subHead.toLowerCase() !== "task") {
      return { ok: false, error: `Unknown command: "${verb}". Type "help" for available commands.` };
    }
    if (verb === "add") {
      if (!subRest) {
        return { ok: false, error: "Missing task title. Usage: task add <title>" };
      }
      if (subRest.length < MIN_TASK_TITLE_LENGTH) {
        return { ok: false, error: `Task title must be at least ${MIN_TASK_TITLE_LENGTH} characters.` };
      }
      if (subRest.length > MAX_TASK_TITLE_LENGTH) {
        return { ok: false, error: `Task title must be ${MAX_TASK_TITLE_LENGTH} characters or fewer.` };
      }
      return { ok: true, kind: "TASK", action: "TASK_ADD", title: subRest, normalized: `task add ${subRest}` };
    }
    if (!subRest) {
      return { ok: false, error: "Missing task ID. Usage: task delete <id>" };
    }
    const taskId = parsePositiveInt(subRest);
    if (!taskId) {
      return { ok: false, error: `Invalid task ID "${subRest}". Provide a positive integer task ID.` };
    }
    return { ok: true, kind: "TASK", action: "TASK_DELETE", taskId, normalized: `task delete ${taskId}` };
  }

  if (verb === "task") {
    if (!rest) {
      return { ok: false, error: "Missing task subcommand. Use: task add <title>, task done <id>, or task delete <id>." };
    }
    const { head: subHead, rest: subRest } = splitFirstToken(rest);
    const sub = subHead.toLowerCase();

    if (sub === "add" || sub === "create") {
      if (!subRest) {
        return { ok: false, error: "Missing task title. Usage: task add <title>" };
      }
      if (subRest.length < MIN_TASK_TITLE_LENGTH) {
        return { ok: false, error: `Task title must be at least ${MIN_TASK_TITLE_LENGTH} characters.` };
      }
      if (subRest.length > MAX_TASK_TITLE_LENGTH) {
        return { ok: false, error: `Task title must be ${MAX_TASK_TITLE_LENGTH} characters or fewer.` };
      }
      return { ok: true, kind: "TASK", action: "TASK_ADD", title: subRest, normalized: `task add ${subRest}` };
    }

    if (sub === "done" || sub === "complete") {
      if (!subRest) {
        return { ok: false, error: "Missing task ID. Usage: task done <id>" };
      }
      const taskId = parsePositiveInt(subRest);
      if (!taskId) {
        return { ok: false, error: `Invalid task ID "${subRest}". Provide a positive integer task ID.` };
      }
      return { ok: true, kind: "TASK", action: "TASK_DONE", taskId, normalized: `task done ${taskId}` };
    }

    if (sub === "delete" || sub === "rm" || sub === "remove") {
      if (!subRest) {
        return { ok: false, error: "Missing task ID. Usage: task delete <id>" };
      }
      const taskId = parsePositiveInt(subRest);
      if (!taskId) {
        return { ok: false, error: `Invalid task ID "${subRest}". Provide a positive integer task ID.` };
      }
      return { ok: true, kind: "TASK", action: "TASK_DELETE", taskId, normalized: `task delete ${taskId}` };
    }

    if (sub === "list") {
      return { ok: true, kind: "TASK", action: "TASK_LIST", normalized: "tasks" };
    }

    return { ok: false, error: `Unknown task subcommand: "${subHead}". Use: task add, task done, or task delete.` };
  }

  // AI commands (preserve argument casing)
  if (verb === "summarize" || verb === "tldr") {
    if (!rest) {
      return { ok: false, error: "Missing text to summarize. Usage: summarize <text>" };
    }
    if (rest.length < MIN_AI_TEXT_LENGTH) {
      return { ok: false, error: `Text too short to summarize. Provide at least ${MIN_AI_TEXT_LENGTH} characters.` };
    }
    return { ok: true, kind: "AI", action: "SUMMARIZE", text: rest, normalized: `summarize ${rest}` };
  }

  if (verb === "humanize" || verb === "rewrite") {
    if (!rest) {
      return { ok: false, error: "Missing text to humanize. Usage: humanize <text>" };
    }
    if (rest.length < MIN_AI_TEXT_LENGTH) {
      return { ok: false, error: `Text too short to humanize. Provide at least ${MIN_AI_TEXT_LENGTH} characters.` };
    }
    return { ok: true, kind: "AI", action: "HUMANIZE", text: rest, normalized: `humanize ${rest}` };
  }

  if (verb === "ask" || verb === "chat" || verb === "cipher") {
    if (!rest) {
      return { ok: false, error: "Missing prompt. Usage: ask <prompt>" };
    }
    return { ok: true, kind: "AI", action: "ASK", text: rest, normalized: `ask ${rest}` };
  }

  return {
    ok: false,
    error: `Unknown command: "${head}". Type "help" for available commands.`,
  };
}

const FOCUS_CREDIT_ACTIONS = new Set([
  "TIMER_START",
  "TIMER_PAUSE",
  "TIMER_RESUME",
  "SESSION_START",
  "SESSION_END",
]);

/**
 * Evaluate state-aware execution guardrails before running a parsed command.
 */
export function evaluateCommandGuardrails(parsed, sessionContext = {}) {
  const {
    cvState = "IDLE",
    cvIsLive = false,
    cvBusy = false,
    tamperReason = null,
    timerRunning = false,
    remainingSeconds = 0,
  } = sessionContext;

  const normalizedCvState = String(cvState || "IDLE").toUpperCase();
  const isTampered = normalizedCvState === "TAMPERED";
  const isCvActive = cvIsLive || normalizedCvState === "ACTIVE" || normalizedCvState === "CALIBRATING";

  if (isTampered && FOCUS_CREDIT_ACTIONS.has(parsed.action)) {
    const reasonText = tamperReason ? ` (${String(tamperReason).replaceAll("_", " ")})` : "";
    return {
      allowed: false,
      type: "warning",
      message: `Session integrity locked: TAMPERED${reasonText}. Focus credit commands are disabled.`,
    };
  }

  if (parsed.action === "SESSION_START") {
    if (isCvActive) {
      return {
        allowed: false,
        type: "warning",
        message: `Cannot start a new session: a focus session is already ${normalizedCvState}. Complete it first with "session end".`,
      };
    }
    if (cvBusy) {
      return {
        allowed: false,
        type: "warning",
        message: "Focus session transition is already in progress. Please wait.",
      };
    }
  }

  if (parsed.action === "TIMER_START") {
    if (isCvActive) {
      return {
        allowed: false,
        type: "warning",
        message: `Cannot start timer: an authenticated focus session is already ${normalizedCvState}.`,
      };
    }
    if (timerRunning) {
      return {
        allowed: false,
        type: "warning",
        message: 'Focus timer is already active. Use "pause" or "reset" first.',
      };
    }
  }

  if (parsed.action === "SESSION_END") {
    if (!isCvActive && !timerRunning) {
      return {
        allowed: false,
        type: "warning",
        message: 'No active focus session to complete. Start one with "session start" or "timer <minutes>".',
      };
    }
    if (cvBusy) {
      return {
        allowed: false,
        type: "warning",
        message: "Focus session is currently busy. Please wait.",
      };
    }
  }

  if (parsed.action === "TIMER_PAUSE") {
    if (!timerRunning && !isCvActive) {
      return {
        allowed: false,
        type: "warning",
        message: "No active timer or focus session to pause.",
      };
    }
    if (!timerRunning && isCvActive) {
      return {
        allowed: false,
        type: "warning",
        message: 'Authenticated CV sessions cannot be paused. Use "session end" to complete.',
      };
    }
  }

  if (parsed.action === "TIMER_RESUME") {
    if (timerRunning) {
      return {
        allowed: false,
        type: "warning",
        message: "Focus timer is already running.",
      };
    }
    if (remainingSeconds <= 0) {
      return {
        allowed: false,
        type: "warning",
        message: 'Timer is at 00:00. Start a new timer with "timer <minutes>".',
      };
    }
  }

  return { allowed: true };
}

function sanitizeErrorDetail(raw) {
  if (typeof raw !== "string") return "";
  const singleLine = raw.replace(/\s+/g, " ").trim();
  if (!singleLine || singleLine.startsWith("<!") || singleLine.startsWith("{")) {
    return "";
  }
  return singleLine.length > 180 ? `${singleLine.slice(0, 177)}...` : singleLine;
}

/**
 * Format HTTP error responses into concise, readable messages without raw JSON/stack traces.
 */
export function formatApiError(status, payload, fallbackMessage = "Command failed.") {
  const detail = sanitizeErrorDetail(
    payload?.detail || payload?.error || payload?.message || ""
  );

  if (status === 401) {
    return "Authentication required (401): Your session has expired. Please sign in again.";
  }
  if (status === 403) {
    return `Access denied (403): ${detail || "You do not have permission for this action."}`;
  }
  if (status === 404) {
    return `Not found (404): ${detail || "The requested resource was not found."}`;
  }
  if (status === 429) {
    return "Rate limited (429): Too many requests. Wait a moment and try again.";
  }
  if (status >= 500) {
    return `Server error (${status}): ${detail || "The FocusBuddy service encountered an error."}`;
  }
  return `Request failed (${status}): ${detail || fallbackMessage}`;
}

/**
 * Format network/runtime exceptions into concise, readable messages.
 */
export function formatNetworkError(err) {
  const rawMessage = String(err?.message || "");
  if (err?.name === "TypeError" || /failed to fetch|network|load failed/i.test(rawMessage)) {
    return "Network error: Unable to reach the FocusBuddy server. Check your connection and retry.";
  }
  const clean = sanitizeErrorDetail(rawMessage);
  return clean || "Unexpected error while executing command.";
}
