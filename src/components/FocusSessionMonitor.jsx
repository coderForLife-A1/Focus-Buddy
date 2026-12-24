import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import { apiFetch } from "../lib/api";
import { BTN_DESTRUCTIVE, BTN_PRIMARY, GLASS_PANEL, SEMANTIC_STATUS_STYLES } from "../lib/uiTheme";
import { ErrorBanner } from "./UiFeedback";

const EMPTY_STATUS = {
  state: "IDLE",
  focus_state: "ABSENT",
  focus_score: 0,
  ear_average: 0,
  distraction_count: 0,
  frame_count: 0,
};

const STATUS_STYLES = {
  FOCUSED: SEMANTIC_STATUS_STYLES.FOCUSED,
  DISTRACTED: SEMANTIC_STATUS_STYLES.DISTRACTED,
  DROWSY: SEMANTIC_STATUS_STYLES.DROWSY,
  ABSENT: SEMANTIC_STATUS_STYLES.ABSENT,
  TAMPERED: SEMANTIC_STATUS_STYLES.TAMPERED,
  CALIBRATING: SEMANTIC_STATUS_STYLES.CALIBRATING,
};

function getClassification(status) {
  if (status.state === "TAMPERED" || status.focus_state === "TAMPERED") return "TAMPERED";
  if (status.state === "CALIBRATING") return "CALIBRATING";
  return status.focus_state || "ABSENT";
}

function formatElapsedTime(milliseconds) {
  const totalSeconds = Math.floor(milliseconds / 1000);
  const minutes = Math.floor(totalSeconds / 60).toString().padStart(2, "0");
  const seconds = (totalSeconds % 60).toString().padStart(2, "0");
  return `${minutes}:${seconds}`;
}

function getCameraError(error) {
  const name = error?.name || "Error";
  const message = error?.message || String(error);

  if (name === "NotAllowedError" || name === "PermissionDeniedError") {
    return {
      title: "Camera permission denied",
      message: "Allow camera access in your browser's site settings, then retry.",
    };
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return {
      title: "Camera already in use by another app",
      message: "Close apps such as Zoom, Discord, or OBS, then retry.",
    };
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return {
      title: "No webcam detected",
      message: "Connect a webcam to this device and retry.",
    };
  }
  return { title: name, message };
}

function telemetrySignature(secret, telemetry) {
  const message = [
    telemetry.session_id,
    telemetry.seq,
    telemetry.timestamp,
    Number(telemetry.focused_seconds).toFixed(3),
    Number(telemetry.distracted_seconds).toFixed(3),
    Number(telemetry.drowsy_seconds).toFixed(3),
    Number(telemetry.absent_seconds).toFixed(3),
    Number(telemetry.avg_ear).toFixed(5),
    JSON.stringify(telemetry.tamper_flags),
  ].join("|");
  return crypto.subtle
    .importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"])
    .then((key) => crypto.subtle.sign("HMAC", key, new TextEncoder().encode(message)))
    .then((signature) =>
      Array.from(new Uint8Array(signature), (byte) => byte.toString(16).padStart(2, "0")).join("")
    );
}

class SessionProducer {
    constructor(captureFrame) {
      this.captureFrame = captureFrame;
      this.running = false;
      this.timer = null;
      this.pending = null;
    }

    start() {
      if (this.running) return;
      this.running = true;
      void this.captureNextFrame();
    }

    stop() {
      this.running = false;
      window.clearTimeout(this.timer);
      this.timer = null;
    }

    async captureNextFrame() {
      if (!this.running) return;
      const startedAt = performance.now();
      const pending = this.captureFrame();
      this.pending = pending;
      try {
        await pending;
      } finally {
        if (this.pending === pending) this.pending = null;
        if (this.running) {
          this.timer = window.setTimeout(
            () => void this.captureNextFrame(),
            Math.max(0, 1000 / 30 - (performance.now() - startedAt))
          );
        }
      }
    }
}

const FocusSessionMonitor = forwardRef(function FocusSessionMonitor(
  { taskId = null, autoStartTask = false, onSessionStateChange = null },
  ref
) {
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const streamRef = useRef(null);
  const cameraRequestRef = useRef(0);
  const cameraCancelRef = useRef(null);
  const cameraAvailableRef = useRef(false);
  const cameraDisconnectedRef = useRef(false);
  const endedTrackRef = useRef(null);
  const endedListenerRef = useRef(null);
  const mountedRef = useRef(false);
  const lifecycleVersionRef = useRef(0);
  const runRef = useRef(null);
  const producerRef = useRef(null);
  const samplesRef = useRef([]);
  const sequenceRef = useRef(0);
  const autoStartedTaskRef = useRef(null);
  const batchStartedAtRef = useRef(null);
  const lastFrameSampleAtRef = useRef(null);
  const heartbeatIntervalRef = useRef(5000);
  const lastFrameUiUpdateRef = useRef(0);
  const displayedClassificationRef = useRef("ABSENT");
  const sessionStartedAtRef = useRef(null);
  const [status, setStatus] = useState(EMPTY_STATUS);
  const [heartbeatState, setHeartbeatState] = useState("pending");
  const [elapsedMilliseconds, setElapsedMilliseconds] = useState(0);
  const [error, setError] = useState("");
  const [cameraError, setCameraError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [completionSummary, setCompletionSummary] = useState(null);
  const [showCompletionModal, setShowCompletionModal] = useState(false);

  const stopCamera = useCallback(() => {
    cameraCancelRef.current?.();
    cameraCancelRef.current = null;
    cameraRequestRef.current += 1;
    cameraAvailableRef.current = false;
    producerRef.current?.stop();
    producerRef.current = null;
    const stream = streamRef.current;
    if (endedTrackRef.current && endedListenerRef.current) {
      endedTrackRef.current.removeEventListener("ended", endedListenerRef.current);
    }
    endedTrackRef.current = null;
    endedListenerRef.current = null;
    stream?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    if (videoRef.current) videoRef.current.srcObject = null;
  }, []);

  const flushTelemetry = useCallback(async () => {
    const run = runRef.current;
    if (!run || run.state !== "ACTIVE" || samplesRef.current.length === 0) return;

    const batch = samplesRef.current.splice(0);
    const earSamples = batch.filter(
      (item) => Number.isFinite(item.ear) && item.duration_seconds > 0
    );
    const batchSeconds = (state) =>
      Number(
        batch
          .filter((item) => item.state === state)
          .reduce((sum, item) => sum + item.duration_seconds, 0)
          .toFixed(3)
      );
    const earDuration = earSamples.reduce((sum, item) => sum + item.duration_seconds, 0);
    const telemetry = {
      session_id: run.session_id,
      seq: sequenceRef.current + 1,
      timestamp: Date.now(),
      focused_seconds: batchSeconds("FOCUSED"),
      distracted_seconds: batchSeconds("DISTRACTED"),
      drowsy_seconds: batchSeconds("DROWSY"),
      absent_seconds: batchSeconds("ABSENT"),
      avg_ear: Number(
        (earDuration
          ? earSamples.reduce(
              (sum, item) => sum + item.ear * item.duration_seconds,
              0
            ) / earDuration
          : 0
        ).toFixed(5)
      ),
      tamper_flags: [],
    };
    setHeartbeatState("pending");
    try {
      telemetry.signature = await telemetrySignature(run.hmac_secret, telemetry);
      const { response, payload } = await apiFetch(
        `/api/sessions/${run.session_id}/telemetry`,
        { method: "POST", body: JSON.stringify(telemetry) }
      );
      if (!response.ok) {
        if (response.status === 403) {
          runRef.current = { ...run, state: "TAMPERED" };
          setStatus((previous) => ({
            ...previous,
            state: "TAMPERED",
            tamper_reason: payload?.detail || "telemetry_rejected",
          }));
        }
        throw new Error(payload?.detail || "Telemetry was rejected.");
      }
      sequenceRef.current = telemetry.seq;
      batchStartedAtRef.current = performance.now();
      displayedClassificationRef.current = getClassification(payload);
      setStatus((previous) => ({
        ...previous,
        ...payload,
      }));
      setHeartbeatState("success");
    } catch (telemetryError) {
      setHeartbeatState("failed");
      samplesRef.current.unshift(...batch);
      throw telemetryError;
    }
  }, []);

  const startCamera = useCallback(async () => {
    cameraCancelRef.current?.();
    const requestId = ++cameraRequestRef.current;
    let isCancelled = false;
    const cancelRequest = () => {
      isCancelled = true;
    };
    cameraCancelRef.current = cancelRequest;
    let stream;
    setCameraError(null);
    cameraDisconnectedRef.current = false;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } },
        audio: false,
      });
      if (isCancelled || requestId !== cameraRequestRef.current || !mountedRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        if (cameraCancelRef.current === cancelRequest) cameraCancelRef.current = null;
        return false;
      }

      streamRef.current = stream;
      cameraAvailableRef.current = true;
      const videoTrack = stream.getVideoTracks()[0];
      if (videoTrack) {
        const handleEnded = () => {
          if (streamRef.current !== stream) return;
          cameraDisconnectedRef.current = true;
          samplesRef.current = [];
          stopCamera();
          if (mountedRef.current) {
            setCameraError({
              title: "Camera disconnected mid-session",
              message: "Reconnect the webcam to continue, or end the session.",
            });
          }
        };
        endedTrackRef.current = videoTrack;
        endedListenerRef.current = handleEnded;
        videoTrack.addEventListener("ended", handleEnded);
      }
      if (!videoRef.current) throw new Error("Camera preview is unavailable.");
      videoRef.current.srcObject = stream;
      await videoRef.current.play();
      if (
        isCancelled ||
        requestId !== cameraRequestRef.current ||
        !cameraAvailableRef.current
      ) {
        return false;
      }
      if (cameraCancelRef.current === cancelRequest) cameraCancelRef.current = null;
    } catch (cameraFailure) {
      if (isCancelled || requestId !== cameraRequestRef.current || !mountedRef.current) {
        stream?.getTracks().forEach((track) => track.stop());
        if (cameraCancelRef.current === cancelRequest) cameraCancelRef.current = null;
        return false;
      }
      const mappedError = getCameraError(cameraFailure);
      stopCamera();
      if (mountedRef.current) setCameraError(mappedError);
      return false;
    }

    const captureFrame = async () => {
      if (!runRef.current || !cameraAvailableRef.current) return;
      try {
        const video = videoRef.current;
        const canvas = canvasRef.current;
        if (!video?.videoWidth || !canvas) {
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
        if (!cameraAvailableRef.current || !runRef.current) return;
        if (!response.ok) throw new Error(payload?.detail || "Unable to process camera frame.");

        const sampledAt = performance.now();
        const enteringActive =
          payload.state === "ACTIVE" && runRef.current.state !== "ACTIVE";
        if (enteringActive) {
          samplesRef.current = [];
          batchStartedAtRef.current = sampledAt;
          lastFrameSampleAtRef.current = null;
          runRef.current = { ...runRef.current, state: "ACTIVE" };
        } else if (batchStartedAtRef.current === null) {
          batchStartedAtRef.current = sampledAt;
        }
        const previousSampledAt = lastFrameSampleAtRef.current;
        const sample = {
          state: payload.focus_state,
          ear: payload.ear_average,
        };
        sample.duration_seconds = previousSampledAt === null
          ? 1 / 30
          : Math.min((sampledAt - previousSampledAt) / 1000, 1);
        lastFrameSampleAtRef.current = sampledAt;
        samplesRef.current.push(sample);
        const classification = getClassification(payload);
        const classificationChanged = classification !== displayedClassificationRef.current;
        if (
          classificationChanged ||
          sampledAt - lastFrameUiUpdateRef.current >= 350
        ) {
          displayedClassificationRef.current = classification;
          lastFrameUiUpdateRef.current = sampledAt;
          setStatus((previous) => ({
            ...previous,
            ...payload,
          }));
        }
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
        if (!cameraAvailableRef.current) return;
        setError(captureError.message || "Focus monitoring stopped unexpectedly.");
        stopCamera();
        return;
      }
    };

    producerRef.current = new SessionProducer(captureFrame);
    producerRef.current.start();
    return true;
  }, [flushTelemetry, stopCamera]);

  const startSession = async (overrideTaskId = undefined) => {
    const effectiveTaskId = overrideTaskId !== undefined ? overrideTaskId : taskId;
    const lifecycleVersion = lifecycleVersionRef.current;
    setBusy(true);
    setError("");
    setCameraError(null);
    setCompletionSummary(null);
    setShowCompletionModal(false);
    try {
      if (!navigator.mediaDevices?.getUserMedia || !crypto.subtle) {
        throw new Error("Camera access and Web Crypto are required for focus monitoring.");
      }
      const { response, payload } = await apiFetch("/api/sessions/start", {
        method: "POST",
        body: JSON.stringify(effectiveTaskId ? { task_id: effectiveTaskId } : {}),
      });
      if (!response.ok) throw new Error(payload?.detail || "Unable to start a focus session.");

      if (!mountedRef.current || lifecycleVersion !== lifecycleVersionRef.current) {
        await apiFetch(`/api/sessions/${payload.session_id}/complete`, { method: "POST" });
        return;
      }
      runRef.current = payload;
      samplesRef.current = [];
      sequenceRef.current = 0;
      batchStartedAtRef.current = null;
      lastFrameSampleAtRef.current = null;
      heartbeatIntervalRef.current = payload.heartbeat_interval_seconds * 1000;
      sessionStartedAtRef.current = Date.now();
      setElapsedMilliseconds(0);
      setHeartbeatState("pending");
      displayedClassificationRef.current = getClassification(payload);
      lastFrameUiUpdateRef.current = performance.now();
      setStatus(payload);
      const cameraStarted = await startCamera();
      if (lifecycleVersion !== lifecycleVersionRef.current) return;
      if (!cameraStarted && runRef.current) {
        await apiFetch(`/api/sessions/${runRef.current.session_id}/complete`, { method: "POST" });
        runRef.current = null;
      }
    } catch (startError) {
      stopCamera();
      if (mountedRef.current) setError(startError.message || "Unable to start focus monitoring.");
      if (runRef.current) {
        await apiFetch(`/api/sessions/${runRef.current.session_id}/complete`, { method: "POST" });
        runRef.current = null;
      }
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const reconnectCamera = async () => {
    if (!runRef.current || busy) return;
    setBusy(true);
    setError("");
    try {
      await startCamera();
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  useEffect(() => {
    if (autoStartTask && taskId && autoStartedTaskRef.current !== taskId) {
      autoStartedTaskRef.current = taskId;
      void startSession();
    }
  }, [autoStartTask, taskId]);

  const isLive = Boolean(runRef.current);

  useEffect(() => {
    onSessionStateChange?.({
      state: status.state || "IDLE",
      isLive,
      busy,
      tamperReason: status.tamper_reason || null,
    });
  }, [status.state, status.tamper_reason, isLive, busy, onSessionStateChange]);

  useImperativeHandle(
    ref,
    () => ({
      startSession: (overrideTaskId) => startSession(overrideTaskId),
      completeSession: () => completeSession(),
      getState: () => ({
        state: status.state || "IDLE",
        isLive: Boolean(runRef.current),
        busy,
        tamperReason: status.tamper_reason || null,
      }),
    }),
    [status.state, status.tamper_reason, busy]
  );

  useEffect(() => {
    if (!isLive || sessionStartedAtRef.current === null) return undefined;
    const updateElapsedTime = () => {
      setElapsedMilliseconds(Date.now() - sessionStartedAtRef.current);
    };
    updateElapsedTime();
    const timer = window.setInterval(updateElapsedTime, 350);
    return () => window.clearInterval(timer);
  }, [isLive]);

  useEffect(() => {
    const handleDeviceChange = async () => {
      if (!cameraDisconnectedRef.current || !navigator.mediaDevices?.enumerateDevices) return;
      try {
        const devices = await navigator.mediaDevices.enumerateDevices();
        if (
          mountedRef.current &&
          cameraDisconnectedRef.current &&
          devices.some((device) => device.kind === "videoinput")
        ) {
          cameraDisconnectedRef.current = false;
          setCameraError(null);
        }
      } catch (deviceError) {
        if (mountedRef.current) {
          setError(deviceError.message || "Unable to check for reconnected cameras.");
        }
      }
    };

    navigator.mediaDevices?.addEventListener?.("devicechange", handleDeviceChange);
    return () =>
      navigator.mediaDevices?.removeEventListener?.("devicechange", handleDeviceChange);
  }, []);

  const completeSession = async () => {
    if (!runRef.current) return;
    setBusy(true);
    const pendingFrame = producerRef.current?.pending;
    stopCamera();
    try {
      await pendingFrame;
      await flushTelemetry();
      const sessionId = runRef.current.session_id;
      const { response, payload } = await apiFetch(
        `/api/sessions/${sessionId}/complete`,
        { method: "POST" }
      );
      if (!response.ok) throw new Error(payload?.detail || "Unable to complete focus session.");
      setStatus(payload);
      runRef.current = null;
      let generatedSummary = payload.summary || null;
      if (!generatedSummary) {
        try {
          const summaryResult = await apiFetch(
            `/api/sessions/${sessionId}/summary`,
            { method: "GET" }
          );
          if (summaryResult.response.ok) {
            generatedSummary = summaryResult.payload;
          } else {
            throw new Error(
              summaryResult.payload?.detail ||
                "Session completed, but its summary could not be loaded."
            );
          }
        } catch (summaryError) {
          setError(
            summaryError.message ||
              "Session completed, but its summary could not be loaded."
          );
        }
      }
      setCompletionSummary(generatedSummary);
      setShowCompletionModal(true);
    } catch (completeError) {
      setError(completeError.message || "Unable to complete focus session.");
    } finally {
      setBusy(false);
    }
  };

  useEffect(
    () => {
      mountedRef.current = true;
      return () => {
        mountedRef.current = false;
        lifecycleVersionRef.current += 1;
        stopCamera();
        const run = runRef.current;
        if (run?.session_id) {
          apiFetch(`/api/sessions/${run.session_id}/complete`, { method: "POST" }).catch(() => {});
        }
      };
    },
    [stopCamera]
  );

  const classification = getClassification(status);
  const heartbeatStyles = {
    pending: "bg-amber-300",
    success: "bg-emerald-400",
    failed: "bg-rose-400",
  };
  const calibrationProgress = Math.min((elapsedMilliseconds / 5000) * 100, 100);

  const stateBadgeStyle =
    status.state === "ACTIVE"
      ? SEMANTIC_STATUS_STYLES.FOCUSED
      : status.state === "CALIBRATING"
        ? SEMANTIC_STATUS_STYLES.CALIBRATING
        : status.state === "TAMPERED"
          ? SEMANTIC_STATUS_STYLES.TAMPERED
          : SEMANTIC_STATUS_STYLES.ABSENT;

  return (
    <section className={`mx-auto mt-4 w-full max-w-7xl ${GLASS_PANEL} p-5 text-zinc-100`}>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-xs uppercase tracking-[0.2em] text-cyan-300/80">CV focus monitor</p>
          <h2 className="mt-1 text-lg font-semibold text-cyan-100">Authenticated focus session</h2>
          <p className="mt-1 text-sm text-zinc-400">
            Camera frames are processed locally by the FocusBuddy CV service; only signed metrics are stored.
          </p>
        </div>
        <span className={`rounded-full border px-3 py-1 text-xs font-medium uppercase tracking-wider ${stateBadgeStyle}`}>
          {status.state}
        </span>
      </div>

      <div className={`mt-4 grid gap-4 ${isLive ? "grid-cols-1" : "md:grid-cols-[220px_1fr]"}`}>
        <div
          className={`relative aspect-video w-full overflow-hidden rounded-xl border bg-black ${
            classification === "TAMPERED"
              ? "animate-pulse border-rose-500/90 ring-2 ring-rose-500/30"
              : "border-white/10"
          } ${isLive ? "" : "hidden"}`}
        >
          <video
            ref={videoRef}
            muted
            playsInline
            className="absolute inset-0 h-full w-full scale-x-[-1] object-cover"
            aria-label="Focus monitoring camera preview"
          />
          <div className="pointer-events-none absolute inset-x-2 top-2 flex items-start justify-between gap-2 sm:inset-x-3 sm:top-3">
            <div className="min-w-0">
              <span
                aria-live="polite"
                className={`inline-flex max-w-full items-center rounded-full border px-2.5 py-1 text-[10px] font-bold tracking-[0.12em] shadow-lg backdrop-blur-md sm:px-3 sm:text-xs ${
                  STATUS_STYLES[classification] || STATUS_STYLES.ABSENT
                }`}
              >
                {classification}
              </span>
              {classification === "CALIBRATING" ? (
                <div
                  className="mt-1.5 h-1 w-20 overflow-hidden rounded-full bg-black/50 sm:w-24"
                  aria-label="Calibration progress"
                  role="progressbar"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={Math.round(calibrationProgress)}
                >
                  <div
                    className="h-full bg-sky-300 transition-[width] duration-300"
                    style={{ width: `${calibrationProgress}%` }}
                  />
                </div>
              ) : null}
            </div>
            <div className="flex max-w-[72%] flex-wrap items-center justify-end gap-1.5 text-[9px] font-medium text-white sm:gap-2 sm:text-[10px]">
              <span className="rounded-md border border-white/15 bg-black/60 px-1.5 py-1 font-mono tabular-nums backdrop-blur-md sm:px-2">
                {formatElapsedTime(elapsedMilliseconds)}
              </span>
              <span className="rounded-md border border-white/15 bg-black/60 px-1.5 py-1 font-mono tabular-nums backdrop-blur-md sm:px-2">
                FOCUS {Number(status.focus_score || 0).toFixed(0)}%
              </span>
              {status.ear_average !== null && status.ear_average !== undefined ? (
                <span className="rounded-md border border-white/15 bg-black/60 px-1.5 py-1 font-mono tabular-nums text-white/75 backdrop-blur-md sm:px-2">
                  EAR {Number(status.ear_average || 0).toFixed(2)}
                </span>
              ) : null}
              <span
                className="inline-flex items-center gap-1 rounded-md border border-white/15 bg-black/60 px-1.5 py-1 backdrop-blur-md sm:px-2"
                aria-label={`Telemetry heartbeat ${heartbeatState}`}
                title={`Telemetry heartbeat ${heartbeatState}`}
              >
                <span className={`h-1.5 w-1.5 rounded-full ${heartbeatStyles[heartbeatState]}`} />
                <span className="hidden sm:inline">SYNC</span>
              </span>
            </div>
          </div>
        </div>
        <canvas ref={canvasRef} className="hidden" />
        <div className={`grid grid-cols-2 gap-3 sm:grid-cols-4 ${isLive ? "hidden" : ""}`}>
          <Metric label="Focus score" value={`${Number(status.focus_score || 0).toFixed(1)}%`} />
          <Metric label="Average EAR" value={Number(status.ear_average || 0).toFixed(3)} />
          <Metric label="Distractions" value={status.distraction_count || 0} />
          <Metric label="CV state" value={status.focus_state || "ABSENT"} />
        </div>
      </div>

      {status.tamper_reason ? (
        <ErrorBanner
          className="mt-3"
          message={`Monitoring integrity alert: ${status.tamper_reason.replaceAll("_", " ")}.`}
        />
      ) : null}
      {cameraError ? (
        <ErrorBanner
          className="mt-3"
          message={`${cameraError.title}: ${cameraError.message}`}
          onDismiss={() => setCameraError(null)}
        />
      ) : null}
      {error ? (
        <ErrorBanner
          className="mt-3"
          message={error}
          onDismiss={() => setError("")}
        />
      ) : null}

      <div className="mt-4 flex flex-wrap gap-2">
        {!isLive && (
          <button type="button" disabled={busy} onClick={startSession} className={BTN_PRIMARY}>
            {taskId ? "Start Focus on This Task" : "Start Focus Session"}
          </button>
        )}
        {cameraError && !isLive ? (
          <button type="button" disabled={busy} onClick={startSession} className={BTN_PRIMARY}>
            Retry Camera
          </button>
        ) : null}
        {isLive && !cameraAvailableRef.current ? (
          <button type="button" disabled={busy} onClick={reconnectCamera} className={BTN_PRIMARY}>
            Reconnect Camera
          </button>
        ) : null}
        {isLive ? (
          <button type="button" disabled={busy} onClick={completeSession} className={BTN_DESTRUCTIVE}>
            End Session
          </button>
        ) : null}
      </div>
        {showCompletionModal ? (
          <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4"
            role="presentation"
          >
            <section
              role="dialog"
              aria-modal="true"
              aria-labelledby="session-summary-title"
              className="max-h-[85vh] w-full max-w-xl overflow-y-auto rounded-3xl border border-white/15 bg-[#111115] p-6 text-zinc-100 shadow-2xl"
            >
              <div className="flex items-start justify-between gap-4">
                <div>
                  <p className="text-xs uppercase tracking-[0.2em] text-cyan-300/80">Session complete</p>
                  <h2 id="session-summary-title" className="mt-1 text-xl font-semibold text-cyan-100">
                    Your focus summary
                  </h2>
                </div>
                <button
                  type="button"
                  onClick={() => setShowCompletionModal(false)}
                  className="rounded-lg border border-white/20 px-3 py-1 text-sm text-zinc-300 hover:bg-white/10"
                  aria-label="Close session summary"
                >
                  Close
                </button>
              </div>
              {completionSummary ? (
                <>
                  <div className="mt-4 flex items-center gap-3">
                    <span className="text-sm text-zinc-400">Focus grade</span>
                    <span className="rounded-full border border-cyan-300/40 bg-cyan-300/10 px-3 py-1 text-lg font-semibold text-cyan-100">
                      {completionSummary.focus_grade}
                    </span>
                    <span className="text-sm text-zinc-300">
                      {Number(completionSummary.focus_score || 0).toFixed(1)}%
                    </span>
                  </div>
                  <p className="mt-4 whitespace-pre-line text-sm leading-6 text-zinc-300">
                    {completionSummary.summary_text}
                  </p>
                  <h3 className="mt-5 text-sm font-semibold text-cyan-100">Next-session actions</h3>
                  <ul className="mt-2 list-inside list-disc space-y-2 text-sm text-zinc-300">
                    {(completionSummary.action_items || []).map((item, index) => (
                      <li key={`${index}-${item}`}>{item}</li>
                    ))}
                  </ul>
                </>
              ) : (
                <p className="mt-4 text-sm text-zinc-400">
                  The session ended, but the summary is not available right now.
                </p>
              )}
            </section>
          </div>
        ) : null}
    </section>
  );
});

export default FocusSessionMonitor;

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
