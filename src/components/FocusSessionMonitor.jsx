import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch } from "../lib/api";

const EMPTY_STATUS = {
  state: "IDLE",
  focus_state: "ABSENT",
  focus_score: 0,
  ear_average: 0,
  distraction_count: 0,
  frame_count: 0,
};

function telemetrySignature(secret, telemetry) {
  const message = [
    telemetry.sequence,
    Number(telemetry.focus_score).toFixed(2),
    Number(telemetry.ear_average).toFixed(5),
    telemetry.distraction_count,
    telemetry.state,
  ].join("|");
  return crypto.subtle
    .importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"])
    .then((key) => crypto.subtle.sign("HMAC", key, new TextEncoder().encode(message)))
    .then((signature) =>
      Array.from(new Uint8Array(signature), (byte) => byte.toString(16).padStart(2, "0")).join("")
    );
}

export default function FocusSessionMonitor() {
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const streamRef = useRef(null);
  const runRef = useRef(null);
  const samplesRef = useRef([]);
  const sequenceRef = useRef(0);
  const batchStartedAtRef = useRef(null);
  const heartbeatIntervalRef = useRef(5000);
  const loopRef = useRef(false);
  const capturePromiseRef = useRef(null);
  const captureTimerRef = useRef(null);
  const [status, setStatus] = useState(EMPTY_STATUS);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const stopCamera = useCallback(() => {
    loopRef.current = false;
    window.clearTimeout(captureTimerRef.current);
    captureTimerRef.current = null;
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    if (videoRef.current) videoRef.current.srcObject = null;
  }, []);

  const flushTelemetry = useCallback(async () => {
    const run = runRef.current;
    if (!run || run.state === "TAMPERED" || samplesRef.current.length === 0) return;

    const batch = samplesRef.current.splice(0);
    const focusedCount = batch.filter((item) => item.state === "FOCUSED").length;
    const earSamples = batch.map((item) => item.ear).filter(Number.isFinite);
    const telemetry = {
      sequence: sequenceRef.current + 1,
      focus_score: Number(((focusedCount / batch.length) * 100).toFixed(2)),
      ear_average: Number(
        (earSamples.length
          ? earSamples.reduce((sum, value) => sum + value, 0) / earSamples.length
          : 0
        ).toFixed(5)
      ),
      distraction_count: batch.filter((item) => item.state === "DISTRACTED").length,
      state: batch[batch.length - 1].state,
    };
    try {
      telemetry.signature = await telemetrySignature(run.secret, telemetry);
      const { response, payload } = await apiFetch(
        `/api/sessions/${run.session_id}/telemetry`,
        { method: "POST", body: JSON.stringify(telemetry) }
      );
      if (!response.ok) {
        if (
          response.status === 409 ||
          (response.status === 401 && payload?.detail === "Invalid telemetry signature")
        ) {
          runRef.current = { ...run, state: "TAMPERED" };
          setStatus((previous) => ({
            ...previous,
            state: "TAMPERED",
            tamper_reason: payload?.detail || "telemetry_rejected",
          }));
        }
        throw new Error(payload?.detail || "Telemetry was rejected.");
      }
      sequenceRef.current = telemetry.sequence;
      batchStartedAtRef.current += heartbeatIntervalRef.current;
      setStatus((previous) => ({
        ...previous,
        ...payload,
        focus_state: telemetry.state,
      }));
    } catch (telemetryError) {
      samplesRef.current.unshift(...batch);
      throw telemetryError;
    }
  }, []);

  const startCamera = useCallback(async () => {
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } },
      audio: false,
    });
    streamRef.current = stream;
    videoRef.current.srcObject = stream;
    await videoRef.current.play();
    loopRef.current = true;

    const captureNextFrame = async () => {
      if (!loopRef.current || !runRef.current) return;
      try {
        const video = videoRef.current;
        const canvas = canvasRef.current;
        if (!video?.videoWidth || !canvas) {
          window.setTimeout(captureNextFrame, 250);
          return;
        }
        canvas.width = 320;
        canvas.height = Math.round((video.videoHeight / video.videoWidth) * canvas.width);
        canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
        const { response, payload } = await apiFetch(
          `/api/sessions/${runRef.current.session_id}/frame`,
          {
            method: "POST",
            body: JSON.stringify({ image: canvas.toDataURL("image/jpeg", 0.65) }),
          }
        );
        if (!response.ok) throw new Error(payload?.detail || "Unable to process camera frame.");

        const sample = {
          state: payload.focus_state,
          ear: payload.ear_average,
        };
        const sampledAt = performance.now();
        if (batchStartedAtRef.current === null) {
          batchStartedAtRef.current = sampledAt;
        }
        samplesRef.current.push(sample);
        setStatus((previous) => ({
          ...previous,
          ...payload,
          focus_score: previous.focus_score,
          distraction_count: previous.distraction_count,
        }));

        if (payload.state === "TAMPERED") {
          runRef.current = { ...runRef.current, state: "TAMPERED" };
          setError(`Monitoring integrity alert: ${payload.tamper_reason || "tampered session"}.`);
          stopCamera();
          return;
        }
        if (sampledAt - batchStartedAtRef.current >= heartbeatIntervalRef.current) {
          await flushTelemetry();
        }
      } catch (captureError) {
        setError(captureError.message || "Focus monitoring stopped unexpectedly.");
        stopCamera();
        return;
      }
      if (loopRef.current) {
        captureTimerRef.current = window.setTimeout(() => {
          const pending = captureNextFrame();
          capturePromiseRef.current = pending;
          pending.finally(() => {
            if (capturePromiseRef.current === pending) capturePromiseRef.current = null;
          });
        }, 1000);
      }
    };

    const firstCapture = captureNextFrame();
    capturePromiseRef.current = firstCapture;
    firstCapture.finally(() => {
      if (capturePromiseRef.current === firstCapture) capturePromiseRef.current = null;
    });
  }, [flushTelemetry, stopCamera]);

  const startSession = async () => {
    setBusy(true);
    setError("");
    try {
      if (!navigator.mediaDevices?.getUserMedia || !crypto.subtle) {
        throw new Error("Camera access and Web Crypto are required for focus monitoring.");
      }
      const { response, payload } = await apiFetch("/api/sessions/start", {
        method: "POST",
        body: JSON.stringify({}),
      });
      if (!response.ok) throw new Error(payload?.detail || "Unable to start a focus session.");

      runRef.current = payload;
      samplesRef.current = [];
      sequenceRef.current = 0;
      batchStartedAtRef.current = null;
      heartbeatIntervalRef.current = payload.heartbeat_interval_seconds * 1000;
      setStatus(payload);
      await startCamera();
    } catch (startError) {
      stopCamera();
      setError(startError.message || "Unable to start focus monitoring.");
      if (runRef.current) {
        await apiFetch(`/api/sessions/${runRef.current.session_id}/complete`, { method: "POST" });
        runRef.current = null;
      }
    } finally {
      setBusy(false);
    }
  };

  const pauseSession = async () => {
    if (!runRef.current) return;
    setBusy(true);
    try {
      stopCamera();
      await capturePromiseRef.current;
      await flushTelemetry();
      const { response, payload } = await apiFetch(
        `/api/sessions/${runRef.current.session_id}/pause`,
        { method: "POST" }
      );
      if (!response.ok) throw new Error(payload?.detail || "Unable to pause focus monitoring.");
      runRef.current = { ...runRef.current, ...payload };
      batchStartedAtRef.current = null;
      setStatus(payload);
    } catch (pauseError) {
      setError(pauseError.message);
    } finally {
      setBusy(false);
    }
  };

  const resumeSession = async () => {
    if (!runRef.current) return;
    setBusy(true);
    setError("");
    try {
      const { response, payload } = await apiFetch(
        `/api/sessions/${runRef.current.session_id}/resume`,
        { method: "POST" }
      );
      if (!response.ok) throw new Error(payload?.detail || "Unable to resume focus monitoring.");
      runRef.current = { ...runRef.current, ...payload };
      batchStartedAtRef.current = null;
      setStatus(payload);
      await startCamera();
    } catch (resumeError) {
      setError(resumeError.message || "Unable to resume focus monitoring.");
    } finally {
      setBusy(false);
    }
  };

  const completeSession = async () => {
    if (!runRef.current) return;
    setBusy(true);
    stopCamera();
    try {
      await capturePromiseRef.current;
      await flushTelemetry();
      const { response, payload } = await apiFetch(
        `/api/sessions/${runRef.current.session_id}/complete`,
        { method: "POST" }
      );
      if (!response.ok) throw new Error(payload?.detail || "Unable to complete focus session.");
      setStatus(payload);
      runRef.current = null;
    } catch (completeError) {
      setError(completeError.message || "Unable to complete focus session.");
    } finally {
      setBusy(false);
    }
  };

  useEffect(
    () => () => {
      stopCamera();
      const run = runRef.current;
      if (run?.session_id) {
        apiFetch(`/api/sessions/${run.session_id}/complete`, { method: "POST" }).catch(() => {});
      }
    },
    [stopCamera]
  );

  const isLive = Boolean(runRef.current);
  const isPaused = status.state === "PAUSED";

  return (
    <section className="mx-auto mt-4 w-full max-w-7xl rounded-3xl border border-white/10 bg-[rgba(255,255,255,0.03)] p-5 text-zinc-100 shadow-[0_8px_40px_rgba(0,0,0,0.45)]">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-xs uppercase tracking-[0.2em] text-cyan-300/80">CV focus monitor</p>
          <h2 className="mt-1 text-lg font-semibold text-cyan-100">Authenticated focus session</h2>
          <p className="mt-1 text-sm text-zinc-400">
            Camera frames are processed locally by the FocusBuddy CV service; only signed metrics are stored.
          </p>
        </div>
        <span className="rounded-full border border-cyan-300/30 bg-cyan-300/10 px-3 py-1 text-xs uppercase tracking-wider text-cyan-100">
          {status.state}
        </span>
      </div>

      <div className="mt-4 grid gap-4 md:grid-cols-[220px_1fr]">
        <video
          ref={videoRef}
          muted
          playsInline
          className={`aspect-video w-full rounded-xl border border-white/10 bg-black object-cover ${isLive && !isPaused ? "" : "hidden"}`}
          aria-label="Focus monitoring camera preview"
        />
        <canvas ref={canvasRef} className="hidden" />
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Metric label="Focus score" value={`${Number(status.focus_score || 0).toFixed(1)}%`} />
          <Metric label="Average EAR" value={Number(status.ear_average || 0).toFixed(3)} />
          <Metric label="Distractions" value={status.distraction_count || 0} />
          <Metric label="CV state" value={status.focus_state || "ABSENT"} />
        </div>
      </div>

      {status.tamper_reason ? (
        <p role="alert" className="mt-3 text-sm text-rose-300">
          Monitoring integrity alert: {status.tamper_reason.replaceAll("_", " ")}.
        </p>
      ) : null}
      {error ? <p role="alert" className="mt-3 text-sm text-rose-300">{error}</p> : null}

      <div className="mt-4 flex flex-wrap gap-2">
        {!isLive ? (
          <button type="button" disabled={busy} onClick={startSession} className={buttonClass}>
            Start camera session
          </button>
        ) : isPaused ? (
          <button type="button" disabled={busy} onClick={resumeSession} className={buttonClass}>
            Resume session
          </button>
        ) : (
          <button
            type="button"
            disabled={busy || status.state !== "ACTIVE"}
            onClick={pauseSession}
            className={buttonClass}
          >
            Pause
          </button>
        )}
        {isLive ? (
          <button type="button" disabled={busy} onClick={completeSession} className={`${buttonClass} border-rose-300/30 text-rose-200`}>
            Complete session
          </button>
        ) : null}
      </div>
    </section>
  );
}

const buttonClass =
  "rounded-xl border border-cyan-300/40 bg-cyan-300/10 px-4 py-2 text-sm font-medium text-cyan-100 hover:bg-cyan-300/20 disabled:cursor-not-allowed disabled:opacity-50";

function Metric({ label, value }) {
  return (
    <div className="rounded-xl border border-white/10 bg-black/20 px-3 py-2">
      <p className="text-[11px] uppercase tracking-wider text-zinc-500">{label}</p>
      <p className="mt-1 text-lg font-medium text-cyan-100">{value}</p>
    </div>
  );
}
