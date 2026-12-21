import http.client
import json
import os
from typing import Any, Optional


class SummarizerService:
    """Build post-session summaries locally, optionally using a loopback Ollama model."""

    def generate(self, run: Any) -> dict[str, Any]:
        focus_score = max(0.0, min(100.0, float(run.focus_score or 0.0)))
        grade = self._grade(focus_score)
        total_seconds = sum(
            max(0.0, float(value or 0.0))
            for value in (
                run.focused_seconds,
                run.distracted_seconds,
                run.drowsy_seconds,
                run.absent_seconds,
            )
        )
        breakdown = {
            "distraction": self._signal_breakdown(run.distracted_seconds, total_seconds),
            "drowsiness": self._signal_breakdown(run.drowsy_seconds, total_seconds),
            "absence": self._signal_breakdown(run.absent_seconds, total_seconds),
        }
        tampered = run.state == "TAMPERED" or bool(run.tamper_reason)
        tamper_status = (
            f"Integrity alert: {str(run.tamper_reason or 'session marked tampered').replace('_', ' ')}."
            if tampered
            else "No monitoring integrity issues were recorded."
        )
        action_items = self._action_items(breakdown, grade, tampered)
        narrative = (
            f"You stayed focused for {focus_score:.1f}% of monitored time, earning grade {grade}. "
            f"Use the signal breakdown and next-session actions to make your next block more consistent."
        )
        enriched = self._ollama_narrative(
            narrative,
            {
                "focus_score": round(focus_score, 1),
                "focus_grade": grade,
                "breakdown": breakdown,
                "tamper_status": tamper_status,
            },
        )
        engine_used = "ollama_local" if enriched else "rule_based_local"
        narrative = enriched or narrative
        summary_text = (
            f"Focus score: {focus_score:.1f}% (Grade {grade}).\n\n"
            "Signal breakdown:\n"
            f"Distraction: {self._format_signal(breakdown['distraction'])}\n"
            f"Drowsiness: {self._format_signal(breakdown['drowsiness'])}\n"
            f"Absence: {self._format_signal(breakdown['absence'])}\n\n"
            f"{tamper_status}\n\n{narrative}"
        )
        return {
            "summary_text": summary_text,
            "focus_score": round(focus_score, 1),
            "focus_grade": grade,
            "breakdown": breakdown,
            "tamper_status": tamper_status,
            "action_items": action_items,
            "engine_used": engine_used,
        }

    @staticmethod
    def _grade(score: float) -> str:
        if score >= 90:
            return "A"
        if score >= 80:
            return "B"
        if score >= 70:
            return "C"
        if score >= 60:
            return "D"
        if score >= 50:
            return "E"
        return "F"

    @staticmethod
    def _signal_breakdown(seconds: float, total_seconds: float) -> dict[str, Any]:
        duration = max(0.0, float(seconds or 0.0))
        percentage = duration / total_seconds * 100 if total_seconds else 0.0
        if duration == 0:
            level = "none"
        elif percentage < 10:
            level = "low"
        elif percentage < 25:
            level = "moderate"
        else:
            level = "high"
        return {
            "seconds": round(duration, 1),
            "percentage": round(percentage, 1),
            "level": level,
        }

    @staticmethod
    def _format_signal(signal: dict[str, Any]) -> str:
        return (
            f"{signal['seconds']:.1f}s ({signal['percentage']:.1f}%, "
            f"{signal['level']} spikes)"
        )

    @staticmethod
    def _action_items(
        breakdown: dict[str, dict[str, Any]],
        grade: str,
        tampered: bool,
    ) -> list[str]:
        items = []
        if tampered:
            items.append("Keep the camera unobstructed and complete the calibration check.")
        if breakdown["distraction"]["level"] in {"moderate", "high"}:
            items.append("Silence notifications and close unrelated tabs before starting.")
        if breakdown["drowsiness"]["level"] in {"moderate", "high"}:
            items.append("Take a short movement and water break before the next focus block.")
        if breakdown["absence"]["level"] in {"moderate", "high"}:
            items.append("Position the camera at eye level and stay in frame during the session.")
        if grade in {"D", "E", "F"}:
            items.append("Choose one specific deliverable and work in a distraction-free 25-minute block.")
        else:
            items.append("Repeat the setup that supported this focus score in your next block.")
        while len(items) < 2:
            items.append("Write down the next concrete step before starting your next focus session.")
        return items[:3]

    @staticmethod
    def _ollama_narrative(narrative: str, facts: dict[str, Any]) -> Optional[str]:
        request_body = json.dumps(
            {
                "model": os.getenv("FOCUSBUDDY_OLLAMA_MODEL", "llama3.2"),
                "prompt": (
                    "Rewrite the following post-session narrative in one concise, supportive "
                    "sentence. Do not invent facts, numbers, diagnoses, or recommendations. "
                    f"Use only these verified facts: {json.dumps(facts, separators=(',', ':'))}. "
                    f"Original narrative: {narrative}"
                ),
                "stream": False,
            }
        )
        connection: Optional[http.client.HTTPConnection] = None
        try:
            connection = http.client.HTTPConnection("127.0.0.1", 11434, timeout=1.0)
            connection.request(
                "POST",
                "/api/generate",
                body=request_body,
                headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            if response.status != 200:
                return None
            payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict):
                return None
            generated = str(payload.get("response") or "").strip()
            return generated[:600] if generated else None
        except (
            http.client.HTTPException,
            OSError,
            TimeoutError,
            UnicodeDecodeError,
            ValueError,
            TypeError,
        ):
            return None
        finally:
            if connection is not None:
                connection.close()
