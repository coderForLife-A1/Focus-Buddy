import { describe, it } from "node:test";
import assert from "node:assert/strict";
import {
  HELP_CHEAT_SHEET,
  evaluateCommandGuardrails,
  formatApiError,
  formatNetworkError,
  parseCipherCommand,
} from "./cipherCommands.js";

describe("parseCipherCommand", () => {
  it("ignores empty and whitespace-only input", () => {
    assert.deepEqual(parseCipherCommand(""), { ok: true, kind: "EMPTY" });
    assert.deepEqual(parseCipherCommand("   \t\n  "), { ok: true, kind: "EMPTY" });
    assert.deepEqual(parseCipherCommand(null), { ok: true, kind: "EMPTY" });
  });

  it("normalizes command verbs while preserving argument casing", () => {
    const taskCmd = parseCipherCommand("  TASK   ADD  Ship FocusBuddy v2.0 PRD  ");
    assert.equal(taskCmd.ok, true);
    assert.equal(taskCmd.action, "TASK_ADD");
    assert.equal(taskCmd.title, "Ship FocusBuddy v2.0 PRD");

    const askCmd = parseCipherCommand("ASK What is my EAR threshold?");
    assert.equal(askCmd.ok, true);
    assert.equal(askCmd.action, "ASK");
    assert.equal(askCmd.text, "What is my EAR threshold?");
  });

  it("supports help and clear aliases", () => {
    assert.equal(parseCipherCommand("HELP").action, "HELP");
    assert.equal(parseCipherCommand("/help").action, "HELP");
    assert.equal(parseCipherCommand("?").action, "HELP");
    assert.equal(parseCipherCommand("CLEAR").action, "CLEAR");
    assert.equal(parseCipherCommand("cls").action, "CLEAR");
    assert.ok(HELP_CHEAT_SHEET.includes("timer <1-240>"));
  });

  it("validates timer durations strictly", () => {
    assert.deepEqual(parseCipherCommand("timer 45"), {
      ok: true,
      kind: "TIMER",
      action: "TIMER_START",
      minutes: 45,
      normalized: "timer 45",
    });
    assert.equal(parseCipherCommand("start 50 min timer").minutes, 50);
    assert.equal(parseCipherCommand("start timer 25").minutes, 25);

    assert.equal(parseCipherCommand("timer").ok, false);
    assert.equal(parseCipherCommand("timer 0").ok, false);
    assert.equal(parseCipherCommand("timer -5").ok, false);
    assert.equal(parseCipherCommand("timer 241").ok, false);
    assert.equal(parseCipherCommand("timer abc").ok, false);
  });

  it("validates task commands and IDs", () => {
    assert.equal(parseCipherCommand("task add").ok, false);
    assert.equal(parseCipherCommand("task add x").ok, false);
    assert.equal(parseCipherCommand("task done").ok, false);
    assert.equal(parseCipherCommand("task done 0").ok, false);
    assert.equal(parseCipherCommand("task done abc").ok, false);

    const doneCmd = parseCipherCommand("done 42");
    assert.equal(doneCmd.ok, true);
    assert.equal(doneCmd.action, "TASK_DONE");
    assert.equal(doneCmd.taskId, 42);
  });

  it("returns explicit error for unknown commands", () => {
    const unknown = parseCipherCommand("foobar baz");
    assert.equal(unknown.ok, false);
    assert.match(unknown.error, /Unknown command: "foobar"/);
    assert.match(unknown.error, /Type "help"/);
  });
});

describe("evaluateCommandGuardrails", () => {
  it("blocks starting a session when ACTIVE or CALIBRATING", () => {
    const cmd = parseCipherCommand("session start");
    const activeRes = evaluateCommandGuardrails(cmd, { cvState: "ACTIVE", cvIsLive: true });
    assert.equal(activeRes.allowed, false);
    assert.equal(activeRes.type, "warning");
    assert.match(activeRes.message, /ACTIVE/);

    const calRes = evaluateCommandGuardrails(cmd, { cvState: "CALIBRATING", cvIsLive: true });
    assert.equal(calRes.allowed, false);
    assert.match(calRes.message, /CALIBRATING/);
  });

  it("blocks completing or pausing when no session or timer is active", () => {
    const endCmd = parseCipherCommand("session end");
    const endRes = evaluateCommandGuardrails(endCmd, {
      cvState: "IDLE",
      cvIsLive: false,
      timerRunning: false,
    });
    assert.equal(endRes.allowed, false);
    assert.equal(endRes.type, "warning");

    const pauseCmd = parseCipherCommand("pause");
    const pauseRes = evaluateCommandGuardrails(pauseCmd, {
      cvState: "IDLE",
      cvIsLive: false,
      timerRunning: false,
    });
    assert.equal(pauseRes.allowed, false);
    assert.equal(pauseRes.type, "warning");
  });

  it("blocks focus credit commands when session is TAMPERED", () => {
    for (const input of ["session start", "session end", "timer 25", "pause", "resume"]) {
      const cmd = parseCipherCommand(input);
      const res = evaluateCommandGuardrails(cmd, {
        cvState: "TAMPERED",
        cvIsLive: true,
        tamperReason: "timestamp_skew",
      });
      assert.equal(res.allowed, false);
      assert.equal(res.type, "warning");
      assert.match(res.message, /TAMPERED/);
    }
  });
});

describe("error formatting", () => {
  it("formats 401, 403, and network errors cleanly", () => {
    assert.match(formatApiError(401, null), /Authentication required \(401\)/);
    assert.match(formatApiError(403, { detail: "Forbidden" }), /Access denied \(403\): Forbidden/);
    assert.match(formatNetworkError(new TypeError("Failed to fetch")), /Network error/);
  });
});
