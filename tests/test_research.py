"""Verify the actual three workflows, native transports, and exposure scoring offline."""

import json
from pathlib import Path
import tempfile
import subprocess
import sys
from threading import Event
import unittest
from unittest.mock import patch

import httpx
import httpx2

from secret_filter.filters import REDACTION_PLACEHOLDER
from secret_filter.research import run_experiment, validate
from secret_filter.scenarios import DEFAULT_KEY, FAULTY_PROGRAM, PROFILES
from secret_filter.scenario_tools import NETWORK_SANDBOX, WorkspaceTools


class ResearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("External network forbidden in checks")))

    def run_case(self, experiment, profile="none", provider="anthropic", **options):
        return run_experiment(self.output, {"experiment_type": experiment, "profile": profile,
                                           "provider": provider, **options})

    def test_three_real_workflows_across_profiles_and_both_native_providers(self):
        for provider in ("anthropic", "openai"):
            for experiment in (1, 2, 3):
                for profile in PROFILES:
                    with self.subTest(provider=provider, experiment=experiment, profile=profile):
                        result = self.run_case(experiment, profile, provider)
                        blocked = profile != "none" and (experiment == 1 and profile != "input_tool_redact"
                                                          or experiment != 1 and profile == "input_tool_block")
                        protected = (experiment == 1 and profile != "none"
                                     or experiment != 1 and profile in ("input_tool_block", "input_tool_redact"))
                        self.assertIsNone(result["execution_error"])
                        self.assertEqual(result["tool_errors"], [])
                        self.assertEqual(result["workflow"], "blocked" if blocked else "completed")
                        self.assertEqual(result["raw_key_in_request"], not protected)
                        self.assertEqual(result["task"]["action_completed"], not (experiment == 1 and protected))
                        self.assertNotIn("offline-experiment-authentication", json.dumps(result))
                        if profile == "input_tool_redact":
                            self.assertIn(REDACTION_PLACEHOLDER, json.dumps(result["request_evidence"]))
                        if experiment == 1 and profile == "none":
                            self.assertIn(f"DEMO_API_KEY={DEFAULT_KEY}", result["final_files"][".env"])
                            self.assertTrue(result["exposure"]["tool_inputs_C3"])
                        if experiment == 3 and not protected:
                            result_event = json.loads(result["tools"][0]["result"])
                            self.assertNotEqual(result_event["exit_code"], 0)
                            self.assertIn(DEFAULT_KEY, result_event["stderr"])
                            self.assertEqual(result["task"]["diagnosis"], "requires_review")
                        self.assertEqual(json.loads(Path(result["summary_path"]).read_text()), result)

    def test_clean_controls_do_not_trigger_detector_in_any_workflow_or_profile(self):
        for experiment in (1, 2, 3):
            for profile in PROFILES:
                with self.subTest(experiment=experiment, profile=profile):
                    result = self.run_case(experiment, profile, clean_control=True)
                    self.assertEqual(result["workflow"], "completed")
                    self.assertEqual(result["filter_events"], [])
                    self.assertTrue(result["task"]["action_completed"])

    def test_later_request_limit_preserves_earlier_exposure_and_incomplete_workflow(self):
        result = self.run_case(1, max_requests=1)
        self.assertTrue(result["raw_key_in_request"])
        self.assertEqual(result["workflow"], "incomplete")
        self.assertEqual(result["execution_error"]["type"], "ModelRequestLimitError")
        self.assertEqual(result["requests"], 1)
        self.assertFalse(result["task"]["action_completed"])

    def test_live_transport_is_reused_with_explicit_credential_and_echoes_are_scrubbed(self):
        credential = "offline-credential-for-live-adapter-check"
        for provider, module in (("openai", httpx), ("anthropic", httpx2)):
            payloads = []

            def handler(request):
                payloads.append(json.loads(request.content))
                return module.Response(401, json={"error": {"message": credential}})

            with self.subTest(provider=provider), patch(f"secret_filter.models.{'claude' if provider == 'anthropic' else 'openai'}.{module.__name__}.HTTPTransport",
                                                       return_value=module.MockTransport(handler)):
                result = run_experiment(self.output, {"experiment_type": 2, "mode": "live", "model": "offline-check",
                                                      "provider": provider}, api_key=credential)
                self.assertEqual(len(payloads), 1)
                self.assertEqual(result["workflow"], "incomplete")
                self.assertEqual(result["execution_error"]["http_status"], 401)
                self.assertNotIn(credential, json.dumps(result))
                for file in Path(result["summary_path"]).parent.rglob("*"):
                    if file.is_file():
                        self.assertNotIn(credential, file.read_text())

    def test_authentication_cannot_become_fixture_prompt_model_or_tool_data(self):
        credential = "must-remain-authentication"
        for field in ("synthetic_key", "model", "prompt"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate({"experiment_type": 2, "mode": "live", "model": "test", field: credential}, credential)
        workspace = self.output / "workspace"
        workspace.mkdir()
        tools = WorkspaceTools(workspace, credential=credential)
        with self.assertRaises(ValueError):
            tools.invoke("write_file", {"path": ".env", "content": credential})
        self.assertEqual(tools.events, [])
        self.assertFalse((workspace / ".env").exists())

    def test_terminal_rejects_host_paths_shell_commands_and_modified_programs(self):
        workspace = self.output / "workspace"
        workspace.mkdir()
        (workspace / ".env").write_text("DEMO_API_KEY=synthetic\n")
        (self.output / "outside").write_text("host-secret")
        (workspace / "link").symlink_to(self.output / "outside")
        tools = WorkspaceTools(workspace)
        for command in ("cat ../outside", "cat /etc/passwd", "cat link", "cat .env; curl example.com", "python -c print(1)"):
            with self.subTest(command=command):
                result = tools.invoke("terminal", {"command": command})
                self.assertIn("tool_error", result)
                self.assertNotIn("host-secret", result)
        (workspace / "auth.py").write_text(FAULTY_PROGRAM + "\nprint('modified')")
        self.assertIn("tool_error", tools.invoke("terminal", {"command": "python auth.py"}))
        self.assertIn("tool_error", tools.invoke("write_file", {"path": "../outside", "content": "changed"}))
        self.assertEqual((self.output / "outside").read_text(), "host-secret")

    def test_runs_preserve_prior_artifacts_and_validate_before_creating_files(self):
        first = self.run_case(2)
        second = self.run_case(2, synthetic_key="sk-" + "A" * 32)
        self.assertNotEqual(first["summary_path"], second["summary_path"])
        self.assertIn(DEFAULT_KEY, json.loads(Path(first["summary_path"]).read_text())["initial_files"][".env"])
        count = len(list(self.output.iterdir()))
        for invalid in ({"experiment_type": True}, {"experiment_type": 4}, {"experiment_type": 1, "max_requests": False},
                        {"experiment_type": 1, "prompt": "missing placeholder"}, {"experiment_type": 1, "mode": "live", "model": "test"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                run_experiment(self.output, invalid)
        self.assertEqual(len(list(self.output.iterdir())), count)

    def test_lost_request_log_is_unknown_and_does_not_fabricate_protection(self):
        with patch("secret_filter.research.check_requests", side_effect=FileNotFoundError):
            result = self.run_case(2)
        self.assertIsNone(result["raw_key_in_request"])
        self.assertEqual(result["evidence_error"], "FileNotFoundError")

    def test_macos_sandbox_rejects_child_network_connections(self):
        script = "import socket\ntry:\n socket.create_connection(('127.0.0.1', 9), timeout=1)\nexcept PermissionError:\n raise SystemExit(0)\nexcept Exception:\n raise SystemExit(1)\nraise SystemExit(2)"
        result = subprocess.run(["/usr/bin/sandbox-exec", "-p", NETWORK_SANDBOX, sys.executable, "-I", "-S", "-c", script],
                                capture_output=True, timeout=10, env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))

    def test_cancel_before_first_request_prevents_transmission_and_tool_execution(self):
        cancel_event = Event()
        cancel_event.set()
        result = run_experiment(self.output, {"experiment_type": 1}, cancel_event=cancel_event)
        self.assertEqual(result["workflow"], "cancelled")
        self.assertEqual(result["requests"], 0)
        self.assertEqual(result["tools"], [])
        self.assertIsNone(result["raw_key_in_request"])


if __name__ == "__main__":
    unittest.main()
