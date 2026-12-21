import { useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import { apiFetch } from "../lib/api";
import useDocumentTitleScramble from "../hooks/useDocumentTitleScramble";

const GLASS_PANEL =
  "rounded-3xl border border-white/10 bg-[rgba(255,255,255,0.03)] backdrop-blur-xl shadow-[0_8px_40px_rgba(0,0,0,0.45)]";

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

const HOLIDAY_COUNTRY = "IN";
const DOW = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function toDateKey(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function parseIsoToDateKey(value) {
  if (!value) return "";
  const dt = new Date(value);
  if (Number.isNaN(dt.getTime())) return "";
  return toDateKey(dt);
}

export default function CalendarPage() {
  useDocumentTitleScramble("Focus Buddy | Task Calendar");

  const [monthDate, setMonthDate] = useState(() => {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), 1);
  });
  const [selectedDateKey, setSelectedDateKey] = useState(() => toDateKey(new Date()));
  const [tasks, setTasks] = useState([]);
  const [events, setEvents] = useState([]);
  const [holidays, setHolidays] = useState([]);
  const [status, setStatus] = useState("Loading calendar data...");
  const [holidayCache, setHolidayCache] = useState({});
  const [eventTitle, setEventTitle] = useState("");
  const [eventStart, setEventStart] = useState(`${toDateKey(new Date())}T10:00`);
  const [eventEnd, setEventEnd] = useState(`${toDateKey(new Date())}T10:25`);
  const [linkedTaskId, setLinkedTaskId] = useState("");
  const [isSavingEvent, setIsSavingEvent] = useState(false);

  const monthLabel = useMemo(
    () => new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric" }).format(monthDate),
    [monthDate]
  );

  const holidayDateLabel = useMemo(
    () => new Intl.DateTimeFormat(undefined, { day: "2-digit", month: "short", year: "numeric" }),
    []
  );

  const eventsMap = useMemo(() => {
    const map = new Map();

    for (const task of tasks) {
      const dateKey = task.due_date || parseIsoToDateKey(task.created_at);
      if (!dateKey) continue;
      const list = map.get(dateKey) || [];
      list.push({ type: task.status === "completed" ? "done" : "todo", text: task.title });
      map.set(dateKey, list);
    }

    for (const event of events) {
      const dateKey = parseIsoToDateKey(event.start_time);
      if (!dateKey) continue;
      const list = map.get(dateKey) || [];
      list.push({ type: "event", text: event.title });
      map.set(dateKey, list);
    }

    for (const holiday of holidays) {
      const dateKey = String(holiday.date || "").trim();
      if (!dateKey) continue;
      const list = map.get(dateKey) || [];
      list.push({ type: "holiday", text: holiday.localName || holiday.name || "Holiday" });
      map.set(dateKey, list);
    }

    return map;
  }, [events, holidays, tasks]);

  const selectedEvents = useMemo(
    () => events.filter((event) => parseIsoToDateKey(event.start_time) === selectedDateKey),
    [events, selectedDateKey]
  );

  const calendarCells = useMemo(() => {
    const year = monthDate.getFullYear();
    const month = monthDate.getMonth();
    const firstDay = new Date(year, month, 1);
    const startDayIdx = firstDay.getDay();
    const daysInMonth = new Date(year, month + 1, 0).getDate();
    const prevMonthDays = new Date(year, month, 0).getDate();

    const cells = [];
    for (let cell = 0; cell < 42; cell += 1) {
      let dateObj;
      let dayNumber;
      let otherMonth = false;

      if (cell < startDayIdx) {
        dayNumber = prevMonthDays - startDayIdx + cell + 1;
        dateObj = new Date(year, month - 1, dayNumber);
        otherMonth = true;
      } else if (cell >= startDayIdx + daysInMonth) {
        dayNumber = cell - (startDayIdx + daysInMonth) + 1;
        dateObj = new Date(year, month + 1, dayNumber);
        otherMonth = true;
      } else {
        dayNumber = cell - startDayIdx + 1;
        dateObj = new Date(year, month, dayNumber);
      }

      const dateKey = toDateKey(dateObj);
      cells.push({ dateObj, dateKey, dayNumber, otherMonth, events: eventsMap.get(dateKey) || [] });
    }
    return cells;
  }, [eventsMap, monthDate]);

  async function loadCalendarData() {
    const [taskResult, eventResult] = await Promise.all([
      apiFetch("/api/tasks", { method: "GET" }),
      apiFetch("/api/calendar/events", { method: "GET" }),
    ]);
    if (!taskResult.response.ok) {
      throw new Error(taskResult.payload?.error || taskResult.payload?.detail || "Failed to load tasks");
    }
    if (!eventResult.response.ok) {
      throw new Error(eventResult.payload?.error || eventResult.payload?.detail || "Failed to load calendar events");
    }
    setTasks(Array.isArray(taskResult.payload?.tasks) ? taskResult.payload.tasks : []);
    setEvents(Array.isArray(eventResult.payload?.events) ? eventResult.payload.events : []);
  }

  async function loadHolidays(year) {
    const cacheKey = `${year}:${HOLIDAY_COUNTRY}`;
    if (holidayCache[cacheKey]) {
      setHolidays(holidayCache[cacheKey]);
      return holidayCache[cacheKey];
    }

    const response = await fetch(`https://date.nager.at/api/v3/PublicHolidays/${year}/${HOLIDAY_COUNTRY}`);
    if (!response.ok) {
      throw new Error("Failed to fetch holidays");
    }

    const rows = await response.json();
    setHolidayCache((prev) => ({ ...prev, [cacheKey]: rows }));
    setHolidays(rows);
    return rows;
  }

  async function refreshCalendar() {
    const year = monthDate.getFullYear();
    setStatus("Loading tasks, focus blocks, and holidays...");
    try {
      await loadCalendarData();
      try {
        const rows = await loadHolidays(year);
        setStatus(`Loaded tasks, focus blocks, and ${rows.length} holiday(s) for India.`);
      } catch (holidayError) {
        setStatus(`Tasks and focus blocks loaded. ${holidayError.message || "Holiday data is unavailable."}`);
      }
    } catch (error) {
      setStatus(error.message || "Could not load calendar data.");
      setHolidays([]);
      setTasks([]);
      setEvents([]);
    }
  }

  useEffect(() => {
    refreshCalendar();
  }, [monthDate]);

  useEffect(() => {
    setEventStart(`${selectedDateKey}T10:00`);
    setEventEnd(`${selectedDateKey}T10:25`);
  }, [selectedDateKey]);

  async function addEvent(event) {
    event.preventDefault();
    const title = eventTitle.trim();
    if (!title || isSavingEvent) return;
    setIsSavingEvent(true);
    try {
      const { response, payload } = await apiFetch("/api/calendar/events", {
        method: "POST",
        body: JSON.stringify({
          title,
          start_time: eventStart,
          end_time: eventEnd,
          linked_task_id: linkedTaskId ? Number(linkedTaskId) : null,
        }),
      });
      if (!response.ok) {
        throw new Error(payload?.error || payload?.detail || "Failed to schedule focus block");
      }
      setEventTitle("");
      setLinkedTaskId("");
      await loadCalendarData();
      setStatus("Focus block scheduled.");
    } catch (error) {
      setStatus(error.message || "Failed to schedule focus block");
    } finally {
      setIsSavingEvent(false);
    }
  }

  async function toggleEventStatus(event) {
    const nextStatus = event.status === "completed" ? "scheduled" : "completed";
    try {
      const { response, payload } = await apiFetch(`/api/calendar/events/${event.id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: nextStatus }),
      });
      if (!response.ok) {
        throw new Error(payload?.error || payload?.detail || "Failed to update focus block");
      }
      await loadCalendarData();
      setStatus("Focus block updated.");
    } catch (error) {
      setStatus(error.message || "Failed to update focus block");
    }
  }

  async function deleteEvent(event) {
    try {
      const { response, payload } = await apiFetch(`/api/calendar/events/${event.id}`, {
        method: "DELETE",
      });
      if (!response.ok) {
        throw new Error(payload?.error || payload?.detail || "Failed to delete focus block");
      }
      await loadCalendarData();
      setStatus("Focus block deleted.");
    } catch (error) {
      setStatus(error.message || "Failed to delete focus block");
    }
  }

  return (
    <section
      className="min-h-screen px-4 pb-10 pt-4 text-zinc-100 md:px-8"
      style={{
        backgroundColor: "#0a0a0c",
        backgroundImage:
          "radial-gradient(circle at 20% 10%, rgba(0,255,255,0.08), transparent 35%), radial-gradient(circle at 80% 25%, rgba(255,255,255,0.06), transparent 30%), radial-gradient(circle at 50% 90%, rgba(0,255,255,0.06), transparent 35%)",
      }}
    >
      <motion.div className="mx-auto grid max-w-7xl gap-4" variants={panelStaggerVariants} initial="hidden" animate="visible">
        <motion.div variants={panelIntroVariants} className={`${GLASS_PANEL} p-5`}>
          <h1 className="text-xl font-semibold text-cyan-100">Task Calendar</h1>
          <p className="mt-1 text-sm text-zinc-400">Calendar overlays task events and public holidays.</p>

          <div className="mt-4 flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setMonthDate(new Date(monthDate.getFullYear(), monthDate.getMonth() - 1, 1))}
              className="rounded-xl border border-white/20 bg-white/5 px-3 py-2 text-sm text-zinc-200 hover:bg-white/10"
            >
              Prev
            </button>
            <div className="rounded-xl border border-white/20 bg-black/25 px-4 py-2 text-sm tracking-wide text-zinc-200">
              {monthLabel}
            </div>
            <button
              type="button"
              onClick={() => setMonthDate(new Date(monthDate.getFullYear(), monthDate.getMonth() + 1, 1))}
              className="rounded-xl border border-white/20 bg-white/5 px-3 py-2 text-sm text-zinc-200 hover:bg-white/10"
            >
              Next
            </button>
            <button
              type="button"
              onClick={() => {
                const now = new Date();
                setSelectedDateKey(toDateKey(now));
                setMonthDate(new Date(now.getFullYear(), now.getMonth(), 1));
              }}
              className="rounded-xl border border-cyan-300/40 bg-cyan-300/10 px-3 py-2 text-sm text-cyan-100 hover:bg-cyan-300/20"
            >
              Today
            </button>
            <button
              type="button"
              onClick={() => {
                setHolidayCache({});
                refreshCalendar();
              }}
              className="rounded-xl border border-white/20 bg-white/5 px-3 py-2 text-sm text-zinc-200 hover:bg-white/10"
            >
              Refresh
            </button>
          </div>

          <p className="mt-3 text-xs text-zinc-400">{status}</p>
        </motion.div>

        <motion.div variants={panelIntroVariants} className={`${GLASS_PANEL} p-5`}>
          <div className="grid grid-cols-7 gap-2">
            {DOW.map((day) => (
              <div key={day} className="rounded-lg bg-white/5 px-2 py-1 text-center text-xs uppercase tracking-[0.14em] text-zinc-400">
                {day}
              </div>
            ))}

            {calendarCells.map((cell) => {
              const todayKey = toDateKey(new Date());
              const isToday = cell.dateKey === todayKey;
              const isSelected = cell.dateKey === selectedDateKey;
              return (
                <button
                  type="button"
                  key={cell.dateKey + cell.dayNumber + String(cell.otherMonth)}
                  onClick={() => setSelectedDateKey(cell.dateKey)}
                  className={[
                    "min-h-28 rounded-xl border p-2 text-left transition",
                    cell.otherMonth ? "border-white/5 bg-black/20 text-zinc-500" : "border-white/10 bg-white/5 text-zinc-100",
                    isSelected ? "ring-2 ring-cyan-300/55" : "",
                    isToday && !isSelected ? "border-cyan-300/40" : "",
                  ].join(" ")}
                >
                  <div className="mb-1 text-xs font-semibold">{cell.dayNumber}</div>
                  <div className="space-y-1">
                    {cell.events.slice(0, 3).map((event, idx) => (
                      <div
                        key={`${cell.dateKey}-${idx}`}
                        className={[
                          "truncate rounded px-1.5 py-0.5 text-[10px]",
                          event.type === "holiday"
                            ? "border border-amber-300/55 bg-amber-300/15 text-amber-100"
                            : event.type === "event"
                              ? "border border-violet-300/45 bg-violet-300/12 text-violet-100"
                              : event.type === "done"
                                ? "border border-emerald-300/45 bg-emerald-300/12 text-emerald-100"
                                : "border border-cyan-300/45 bg-cyan-300/12 text-cyan-100",
                        ].join(" ")}
                        title={event.text}
                      >
                        {event.text}
                      </div>
                    ))}
                    {cell.events.length > 3 ? (
                      <div className="rounded px-1.5 py-0.5 text-[10px] text-zinc-400">+{cell.events.length - 3} more</div>
                    ) : null}
                  </div>
                </button>
              );
            })}
          </div>
        </motion.div>

        <motion.div variants={panelIntroVariants} className={`${GLASS_PANEL} p-5`}>
          <h2 className="text-sm uppercase tracking-[0.18em] text-zinc-300">
            Focus Blocks · {selectedDateKey}
          </h2>
          <form onSubmit={addEvent} className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
            <input
              value={eventTitle}
              onChange={(event) => setEventTitle(event.target.value)}
              placeholder="Focus block title"
              required
              className="h-10 rounded-xl border border-white/15 bg-black/30 px-3 text-sm text-zinc-100 placeholder:text-zinc-500 lg:col-span-2"
            />
            <input
              type="datetime-local"
              value={eventStart}
              onChange={(event) => setEventStart(event.target.value)}
              required
              aria-label="Focus block start"
              className="h-10 rounded-xl border border-white/15 bg-black/30 px-3 text-sm text-zinc-100"
            />
            <input
              type="datetime-local"
              value={eventEnd}
              onChange={(event) => setEventEnd(event.target.value)}
              required
              aria-label="Focus block end"
              className="h-10 rounded-xl border border-white/15 bg-black/30 px-3 text-sm text-zinc-100"
            />
            <select
              value={linkedTaskId}
              onChange={(event) => setLinkedTaskId(event.target.value)}
              aria-label="Link task"
              className="h-10 rounded-xl border border-white/15 bg-black/30 px-3 text-sm text-zinc-100"
            >
              <option value="">No linked task</option>
              {tasks.map((task) => (
                <option key={task.id} value={task.id}>{task.title}</option>
              ))}
            </select>
            <button
              type="submit"
              disabled={isSavingEvent}
              className="h-10 rounded-xl border border-cyan-300/40 bg-cyan-300/10 px-4 text-sm text-cyan-100 hover:bg-cyan-300/20 disabled:opacity-60 sm:col-span-2 lg:col-span-1"
            >
              Schedule Block
            </button>
          </form>

          {selectedEvents.length === 0 ? (
            <p className="mt-4 text-sm text-zinc-400">No focus blocks scheduled for this day.</p>
          ) : (
            <ul className="mt-4 space-y-2">
              {selectedEvents.map((event) => (
                <li key={event.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/10 bg-white/5 px-3 py-2">
                  <div>
                    <div className="text-sm text-zinc-100">{event.title}</div>
                    <div className="text-xs text-zinc-400">
                      {new Date(event.start_time).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}
                      {" – "}
                      {new Date(event.end_time).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}
                      {" · "}{event.status}
                    </div>
                  </div>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => toggleEventStatus(event)}
                      className="rounded-lg border border-white/20 bg-white/5 px-3 py-1 text-xs text-zinc-200 hover:bg-white/10"
                    >
                      {event.status === "completed" ? "Reopen" : "Complete"}
                    </button>
                    <button
                      type="button"
                      onClick={() => deleteEvent(event)}
                      className="rounded-lg border border-rose-300/30 bg-rose-300/5 px-3 py-1 text-xs text-rose-200 hover:bg-rose-300/10"
                    >
                      Delete
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </motion.div>

        <motion.div variants={panelIntroVariants} className={`${GLASS_PANEL} p-5`}>
          <h2 className="text-sm uppercase tracking-[0.18em] text-zinc-300">Holidays In Selected Year</h2>
          {holidays.length === 0 ? (
            <p className="mt-3 text-sm text-zinc-400">No holiday data loaded yet.</p>
          ) : (
            <ul className="mt-3 grid gap-2 md:grid-cols-2">
              {[...holidays]
                .sort((a, b) => String(a.date).localeCompare(String(b.date)))
                .map((holiday) => {
                  const date = new Date(`${holiday.date}T00:00:00`);
                  const label = Number.isNaN(date.getTime()) ? holiday.date : holidayDateLabel.format(date);
                  const name = holiday.localName || holiday.name || "Holiday";
                  return (
                    <li key={`${holiday.date}-${name}`} className="rounded-xl border border-white/10 bg-white/5 px-3 py-2">
                      <div className="text-xs text-amber-100">{label}</div>
                      <div className="text-sm text-zinc-100">{name}</div>
                    </li>
                  );
                })}
            </ul>
          )}
        </motion.div>
      </motion.div>
    </section>
  );
}
