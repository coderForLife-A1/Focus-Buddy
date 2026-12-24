export const PAGE_SHELL_CLASS = "min-h-screen w-full px-4 pb-10 pt-4 text-zinc-100 md:px-8";

export const PAGE_SHELL_STYLE = {
  backgroundColor: "#0a0a0c",
  backgroundImage:
    "radial-gradient(circle at 20% 10%, rgba(0,255,255,0.08), transparent 35%), radial-gradient(circle at 80% 25%, rgba(255,255,255,0.06), transparent 30%), radial-gradient(circle at 50% 90%, rgba(0,255,255,0.06), transparent 35%)",
};

export const GLASS_PANEL =
  "rounded-3xl border border-white/10 bg-[rgba(255,255,255,0.03)] backdrop-blur-xl shadow-[0_8px_40px_rgba(0,0,0,0.45)]";

export const SUB_CARD = "rounded-2xl border border-white/10 bg-white/5";

export const INPUT_CLASS =
  "h-11 rounded-xl border border-white/15 bg-black/30 px-3 text-sm text-zinc-100 outline-none placeholder:text-zinc-500 focus:border-cyan-300/70";

export const BTN_PRIMARY =
  "rounded-xl border border-cyan-300/40 bg-cyan-300/10 px-4 py-2 text-sm font-medium text-cyan-100 transition hover:bg-cyan-300/20 disabled:cursor-not-allowed disabled:opacity-50";

export const BTN_SECONDARY =
  "rounded-xl border border-white/20 bg-white/5 px-4 py-2 text-sm font-medium text-zinc-200 transition hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-50";

export const BTN_DESTRUCTIVE =
  "rounded-xl border border-rose-400/40 bg-rose-500/10 px-4 py-2 text-sm font-medium text-rose-200 transition hover:bg-rose-500/20 disabled:cursor-not-allowed disabled:opacity-50";

/**
 * Shared semantic status palette across FocusBuddy:
 * - FOCUSED / success -> Green
 * - DISTRACTED / DROWSY / warning -> Amber/Orange
 * - TAMPERED / error -> Red
 * - CALIBRATING / info -> Blue
 * - ABSENT / idle -> Slate/Gray
 */
export const SEMANTIC_STATUS_STYLES = {
  FOCUSED: "border-emerald-400/45 bg-emerald-500/15 text-emerald-200",
  success: "border-emerald-400/45 bg-emerald-500/15 text-emerald-200",
  DISTRACTED: "border-amber-400/45 bg-amber-500/15 text-amber-200",
  DROWSY: "border-orange-400/45 bg-orange-500/15 text-orange-200",
  warning: "border-amber-400/45 bg-amber-500/15 text-amber-200",
  TAMPERED: "border-rose-400/55 bg-rose-500/20 text-rose-200",
  error: "border-rose-400/50 bg-rose-500/15 text-rose-200",
  CALIBRATING: "border-sky-400/45 bg-sky-500/15 text-sky-200",
  info: "border-sky-400/40 bg-sky-500/15 text-sky-200",
  ABSENT: "border-slate-400/35 bg-slate-500/20 text-slate-200",
  idle: "border-slate-400/35 bg-slate-500/20 text-slate-200",
};
