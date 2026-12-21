import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from api.summarizer import SummarizerService


def build_run(**overrides):
    values = {
        "focus_score": 82.0,
        "focused_seconds": 82,
        "distracted_seconds": 8,
        "drowsy_seconds": 5,
        "absent_seconds": 5,
        "state": "COMPLETED",
        "tamper_reason": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class SummarizerServiceTests(unittest.TestCase):
    def test_unavailable_loopback_ollama_falls_back_to_local_rule_engine(self):
        with patch("api.summarizer.http.client.HTTPConnection") as connection_factory:
            connection_factory.return_value.request.side_effect = ConnectionRefusedError()
            result = SummarizerService().generate(build_run())

        connection_factory.assert_called_once_with("127.0.0.1", 11434, timeout=1.0)
        connection_factory.return_value.request.assert_called_once()
        request_args = connection_factory.return_value.request.call_args.args
        self.assertEqual(request_args[:2], ("POST", "/api/generate"))
        self.assertEqual(result["engine_used"], "rule_based_local")
        self.assertEqual(result["focus_grade"], "B")
        self.assertGreaterEqual(len(result["action_items"]), 2)
        self.assertLessEqual(len(result["action_items"]), 3)

    def test_reachable_loopback_ollama_only_enriches_narrative(self):
        with patch("api.summarizer.http.client.HTTPConnection") as connection_factory:
            response = connection_factory.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(
                {"response": "A concise locally enriched reflection."}
            ).encode("utf-8")
            result = SummarizerService().generate(build_run())

        connection_factory.assert_called_once_with("127.0.0.1", 11434, timeout=1.0)
        self.assertEqual(result["engine_used"], "ollama_local")
        self.assertIn("A concise locally enriched reflection.", result["summary_text"])
        self.assertIn("Focus score: 82.0% (Grade B).", result["summary_text"])
        self.assertIn("Distraction:", result["summary_text"])
        self.assertGreaterEqual(len(result["action_items"]), 2)

    def test_tampering_and_signal_spikes_have_concrete_actions(self):
        with patch.object(SummarizerService, "_ollama_narrative", return_value=None):
            result = SummarizerService().generate(
                build_run(
                    focus_score=55,
                    focused_seconds=55,
                    distracted_seconds=20,
                    drowsy_seconds=15,
                    absent_seconds=10,
                    state="TAMPERED",
                    tamper_reason="frozen_or_covered_camera",
                )
            )
        self.assertEqual(result["focus_grade"], "E")
        self.assertIn("Integrity alert", result["summary_text"])
        self.assertTrue(any("notifications" in item for item in result["action_items"]))
        self.assertTrue(any("camera unobstructed" in item for item in result["action_items"]))
        self.assertLessEqual(len(result["action_items"]), 3)


if __name__ == "__main__":
    unittest.main()
