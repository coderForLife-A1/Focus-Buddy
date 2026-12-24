import { useEffect, useMemo, useRef, useState } from "react";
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
  SEMANTIC_STATUS_STYLES,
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

export default function TodoPage() {
  useDocumentTitleScramble("Focus Buddy | Task Manager");
  const navigate = useNavigate();

  const [tasks, setTasks] = useState([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [titleInput, setTitleInput] = useState("");
  const [dueDateInput, setDueDateInput] = useState("");
  const [priorityInput, setPriorityInput] = useState("medium");
  const [estimatedMinutesInput, setEstimatedMinutesInput] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const titleInputRef = useRef(null);

  const counts = useMemo(() => {
    const total = tasks.length;
    const done = tasks.filter((task) => task.status === "completed").length;
    return { total, done, open: total - done };
  }, [tasks]);

  async function loadTasks() {
    setIsLoading(true);
    setError("");
    try {
      const { response, payload } = await apiFetch("/api/tasks", { method: "GET" });
      if (!response.ok) {
        throw new Error(payload?.error || payload?.detail || "Failed to load tasks");
      }
      setTasks(Array.isArray(payload?.tasks) ? payload.tasks : []);
    } finally {
      setIsLoading(false);
    }
  }

  useEffect(() => {
    loadTasks().catch((err) => {
      setError(err.message || "Failed to load tasks");
    });
  }, []);

  async function addTodo() {
    const title = titleInput.trim();
    if (!title || isSubmitting) {
      return;
    }

    setIsSubmitting(true);
    try {
      const { response, payload } = await apiFetch("/api/tasks", {
        method: "POST",
        body: JSON.stringify({
          title,
          due_date: dueDateInput || null,
          priority: priorityInput,
          estimated_minutes: estimatedMinutesInput ? Number(estimatedMinutesInput) : null,
        }),
      });

      if (!response.ok) {
        throw new Error(payload?.error || payload?.detail || "Failed to add task");
      }

      await loadTasks();
      setTitleInput("");
      setDueDateInput("");
      setPriorityInput("medium");
      setEstimatedMinutesInput("");
      setStatus("Task added.");
    } catch (err) {
      setError(err.message || "Failed to add task");
    } finally {
      setIsSubmitting(false);
    }
  }

  async function toggleDone(task) {
    try {
      const { response, payload } = await apiFetch(`/api/tasks/${task.id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: task.status === "completed" ? "pending" : "completed" }),
      });

      if (!response.ok) {
        throw new Error(payload?.error || payload?.detail || "Failed to update task");
      }

      await loadTasks();
    } catch (err) {
      setError(err.message || "Failed to update task");
    }
  }

  async function editTask(task) {
    const next = window.prompt("Edit task", task.title || "");
    if (next === null) {
      return;
    }

    const title = next.trim();
    if (!title) {
      setError("Task title cannot be empty.");
      return;
    }

    try {
      const { response, payload } = await apiFetch(`/api/tasks/${task.id}`, {
        method: "PATCH",
        body: JSON.stringify({ title }),
      });

      if (!response.ok) {
        throw new Error(payload?.error || payload?.detail || "Failed to edit task");
      }

      await loadTasks();
      setStatus("Task updated.");
    } catch (err) {
      setError(err.message || "Failed to edit task");
    }
  }

  async function removeTask(task) {
    try {
      const { response, payload } = await apiFetch(`/api/tasks/${task.id}`, { method: "DELETE" });
      if (!response.ok) {
        throw new Error(payload?.error || payload?.detail || "Failed to delete task");
      }
      await loadTasks();
      setStatus("Task deleted.");
    } catch (err) {
      setError(err.message || "Failed to delete task");
    }
  }

  return (
    <section className={PAGE_SHELL_CLASS} style={PAGE_SHELL_STYLE}>
      <motion.div className="mx-auto grid w-full max-w-7xl gap-4 md:grid-cols-12" variants={panelStaggerVariants} initial="hidden" animate="visible">
        <motion.div variants={panelIntroVariants} className={`${GLASS_PANEL} p-5 md:col-span-4`}>
          <h1 className="text-lg font-semibold tracking-wide text-cyan-100">To-Do Manager</h1>
          <p className="mt-1 text-sm text-zinc-400">Your tasks are saved to your account.</p>

          <div className="mt-4 space-y-2 text-sm">
            <div className="flex gap-2">
              <button
                type="button"
                disabled={isLoading}
                onClick={() => loadTasks().catch((err) => setError(err.message || "Failed to load tasks"))}
                className={BTN_SECONDARY}
              >
                {isLoading ? "Refreshing..." : "Refresh"}
              </button>
            </div>
          </div>

          <div className="mt-4 grid grid-cols-3 gap-2 text-center text-sm">
            <div className="rounded-xl border border-white/10 bg-white/5 py-2">
              <div className="text-lg font-semibold text-cyan-100">{counts.total}</div>
              <div className="text-zinc-400">Total</div>
            </div>
            <div className="rounded-xl border border-white/10 bg-white/5 py-2">
              <div className="text-lg font-semibold text-cyan-100">{counts.open}</div>
              <div className="text-zinc-400">Open</div>
            </div>
            <div className="rounded-xl border border-white/10 bg-white/5 py-2">
              <div className="text-lg font-semibold text-cyan-100">{counts.done}</div>
              <div className="text-zinc-400">Done</div>
            </div>
          </div>
        </motion.div>

        <motion.div variants={panelIntroVariants} className={`${GLASS_PANEL} p-5 md:col-span-8`}>
          <div className="flex flex-wrap gap-2">
            <input
              ref={titleInputRef}
              value={titleInput}
              onChange={(e) => setTitleInput(e.target.value)}
              placeholder="Add a task..."
              className={`${INPUT_CLASS} min-w-[200px] flex-1`}
            />
            <input
              value={dueDateInput}
              onChange={(e) => setDueDateInput(e.target.value)}
              type="date"
              aria-label="Due date"
              className={INPUT_CLASS}
            />
            <select
              value={priorityInput}
              onChange={(e) => setPriorityInput(e.target.value)}
              className={INPUT_CLASS}
              aria-label="Task priority"
            >
              <option value="low">Low priority</option>
              <option value="medium">Medium priority</option>
              <option value="high">High priority</option>
            </select>
            <input
              value={estimatedMinutesInput}
              onChange={(e) => setEstimatedMinutesInput(e.target.value)}
              type="number"
              min="1"
              placeholder="Minutes"
              aria-label="Estimated minutes"
              className={`${INPUT_CLASS} w-28`}
            />
            <button
              type="button"
              disabled={isSubmitting}
              onClick={addTodo}
              className={`${BTN_PRIMARY} h-11`}
            >
              {isSubmitting ? "Adding..." : "Add Task"}
            </button>
          </div>

          <ErrorBanner message={error} onDismiss={() => setError("")} className="mt-3" />

          {status && !error ? (
            <p className="mt-3 text-xs text-zinc-400" role="status">{status}</p>
          ) : null}

          <div className="mt-4 space-y-2">
            {isLoading ? (
              <div className="space-y-3">
                <InlineSpinner label="Loading tasks..." />
                <SkeletonGrid count={3} columns="grid-cols-1" />
              </div>
            ) : tasks.length === 0 ? (
              <EmptyStateCard
                title="No tasks yet"
                description="Create your first task to start tracking focus sessions against concrete goals."
                actionLabel="Create First Task"
                onAction={() => titleInputRef.current?.focus()}
              />
            ) : (
              tasks.map((task) => {
                const isDone = task.status === "completed";
                return (
                  <div
                    key={String(task.id)}
                    className="flex flex-col gap-2 rounded-2xl border border-white/10 bg-white/5 px-4 py-3 md:flex-row md:items-center"
                  >
                    <label className="flex min-w-0 items-center gap-3 md:flex-1">
                      <input
                        type="checkbox"
                        checked={isDone}
                        onChange={() => toggleDone(task)}
                        className="h-4 w-4 shrink-0 accent-cyan-300"
                      />
                      <span className={`truncate ${isDone ? "text-zinc-500 line-through" : "text-zinc-100"}`}>
                        {task.title}
                      </span>
                    </label>

                    <div className="flex flex-wrap items-center gap-2 text-xs text-zinc-400">
                      <span className={`rounded-full border px-2 py-0.5 text-[10px] uppercase tracking-wider ${isDone ? SEMANTIC_STATUS_STYLES.success : SEMANTIC_STATUS_STYLES.info}`}>
                        {isDone ? "Done" : "Open"}
                      </span>
                      <span>
                        {task.due_date ? `Due ${task.due_date}` : "No due date"} · {task.priority} priority
                        {task.estimated_minutes ? ` · ${task.estimated_minutes} min` : ""}
                      </span>
                    </div>

                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        onClick={() => navigate("/dashboard", { state: { focusTaskId: task.id } })}
                        className={`${BTN_PRIMARY} px-3 py-1.5 text-xs`}
                      >
                        Start Focus
                      </button>
                      <button
                        type="button"
                        onClick={() => editTask(task)}
                        className={`${BTN_SECONDARY} px-3 py-1.5 text-xs`}
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        onClick={() => removeTask(task)}
                        className={`${BTN_DESTRUCTIVE} px-3 py-1.5 text-xs`}
                      >
                        Delete
                      </button>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </motion.div>
      </motion.div>
    </section>
  );
}
