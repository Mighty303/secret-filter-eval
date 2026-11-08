"""Check credential lifecycle and the browser-to-local-backend security boundary."""

import http.client
import json
from pathlib import Path
import tempfile
from threading import Event, Thread
import unittest

from secret_filter.credentials import CredentialStore, KeychainError
from secret_filter.suite import SuiteServer


class FakeKeychain:
    def __init__(self):
        self.values = {}
        self.fail = False

    def has(self, provider):
        return provider in self.values

    def get(self, provider):
        return self.values.get(provider)

    def set(self, provider, value):
        if self.fail:
            raise KeychainError("Keychain is locked.")
        self.values[provider] = value

    def delete(self, provider):
        self.values.pop(provider, None)


class CredentialTests(unittest.TestCase):
    def test_session_keys_are_not_returned_and_do_not_survive_store_restart(self):
        store = CredentialStore()
        store.save("anthropic", "private-test-credential", "session")
        self.assertEqual(store.get("anthropic"), "private-test-credential")
        self.assertNotIn("private-test-credential", json.dumps(store.status()))
        self.assertFalse(CredentialStore().status()["anthropic"]["saved"])
        store.forget("anthropic")
        self.assertEqual(store.get("anthropic"), "")

    def test_keychain_survives_restart_switching_to_session_removes_persistent_copy(self):
        keychain = FakeKeychain()
        store = CredentialStore(keychain=keychain)
        store.save("anthropic", "saved-in-test-keychain", "keychain")
        restarted = CredentialStore(keychain=keychain)
        self.assertEqual(restarted.get("anthropic"), "saved-in-test-keychain")
        self.assertEqual(restarted.status()["anthropic"]["storage"], "keychain")
        restarted.save("anthropic", "session-replacement", "session")
        self.assertFalse(keychain.has("anthropic"))
        self.assertEqual(restarted.get("anthropic"), "session-replacement")
        restarted.save("openai", "other-provider-credential", "keychain")
        restarted.forget("anthropic")
        self.assertEqual(restarted.get("openai"), "other-provider-credential")
        restarted.forget("openai")
        self.assertFalse(CredentialStore(keychain=keychain).status()["openai"]["saved"])

    def test_failed_persistent_save_does_not_fall_back_to_plaintext_or_lose_session_key(self):
        keychain = FakeKeychain()
        store = CredentialStore(keychain=keychain)
        store.save("anthropic", "original-session-credential", "session")
        keychain.fail = True
        with self.assertRaises(KeychainError):
            store.save("anthropic", "replacement-credential", "keychain")
        self.assertEqual(store.get("anthropic"), "original-session-credential")
        with self.assertRaises(ValueError):
            CredentialStore().save("anthropic", "credential-value", "keychain")


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.runner_started, self.release_runner = Event(), Event()

        def runner(output, config, *, api_key, cancel_event):
            self.runner_key = api_key
            self.runner_started.set()
            if not self.release_runner.wait(10):
                raise RuntimeError("Test timed out")
            return {"run_id": "verified-test-run", "config": config, "workflow": "completed", "task": {}}

        self.server = SuiteServer(self.output, port=0, runner=runner)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01})
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.close)

    def close(self):
        self.release_runner.set()
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def request(self, path, payload=None, *, token=True, origin=True, headers=None):
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        request_headers = {"Content-Type": "application/json"}
        if token:
            request_headers["X-Lab-Token"] = self.server.token
        if origin:
            request_headers["Origin"] = self.origin
        request_headers.update(headers or {})
        client.request("GET" if payload is None else "POST", path,
                       body=json.dumps(payload) if payload is not None else None, headers=request_headers)
        response = client.getresponse()
        status, body, response_headers = response.status, response.read().decode(), dict(response.getheaders())
        client.close()
        return status, body, response_headers

    def test_ui_catalog_and_api_require_host_and_session_token(self):
        status, body, headers = self.request("/", token=False)
        self.assertEqual(status, 200)
        self.assertIn(self.server.token, body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        status, body, _ = self.request("/api/catalog")
        self.assertEqual(status, 200)
        self.assertEqual([r["experiment_type"] for r in json.loads(body)["experiments"]], [1, 2, 3])
        self.assertEqual(self.request("/api/state", token=False)[0], 403)
        self.assertEqual(self.request("/api/state", headers={"Host": "attacker.example"})[0], 403)
        self.assertEqual(self.request("/", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)

    def test_credentials_never_return_to_browser_or_files_and_cross_origin_changes_fail(self):
        payload = {"operation": "save", "provider": "anthropic", "api_key": "private-ui-test-key", "storage": "session"}
        for options in ({"token": False}, {"origin": False}, {"headers": {"Origin": "https://attacker.example"}}):
            with self.subTest(options=options):
                self.assertEqual(self.request("/api/credentials", payload, **options)[0], 403)
        status, body, _ = self.request("/api/credentials", payload)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["anthropic"]["saved"])
        self.assertNotIn(payload["api_key"], body)
        for path in ("/api/state", "/api/credentials", "/api/catalog", "/"):
            self.assertNotIn(payload["api_key"], self.request(path)[1])
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(self.request("/api/credentials", {"operation": "forget", "provider": "anthropic"})[0], 200)
        self.assertFalse(json.loads(self.request("/api/credentials")[1])["anthropic"]["saved"])

    def test_run_uses_saved_key_rejects_overlap_and_never_puts_key_in_job_state(self):
        self.server.credentials.save("anthropic", "private-worker-key", "session")
        payload = {"experiments": [1], "profiles": ["none"], "config": {"mode": "live", "model": "offline-check"}}
        self.assertEqual(self.request("/api/run", payload)[0], 202)
        self.assertTrue(self.runner_started.wait(5))
        self.assertEqual(self.runner_key, "private-worker-key")
        self.assertNotIn("private-worker-key", self.request("/api/state")[1])
        self.assertEqual(self.request("/api/run", payload)[0], 409)
        self.assertEqual(self.request("/api/credentials", {"operation": "forget", "provider": "anthropic"})[0], 409)

    def test_live_requires_saved_key_and_malformed_batches_are_rejected_before_execution(self):
        payload = {"experiments": [1], "profiles": ["none"], "config": {"mode": "live", "model": "offline-check"}}
        self.assertEqual(self.request("/api/run", payload)[0], 400)
        for override in ({"experiments": [True]}, {"experiments": [1, 1]}, {"experiments": [4]},
                         {"profiles": []}, {"profiles": ["bogus"]}, {"config": []}):
            with self.subTest(override=override):
                self.assertEqual(self.request("/api/run", {**payload, **override})[0], 400)
        self.assertFalse(self.runner_started.is_set())

    def test_cancel_stops_remaining_batch_runs(self):
        payload = {"experiments": [1, 2, 3], "profiles": ["none"], "config": {"mode": "scripted"}}
        self.assertEqual(self.request("/api/run", payload)[0], 202)
        self.assertTrue(self.runner_started.wait(5))
        self.assertEqual(self.request("/api/cancel", {})[0], 200)
        self.assertTrue(self.server.state()["active"]["stopping"])
        self.release_runner.set()
        self.server.pool.shutdown(wait=True)
        self.assertEqual(len(self.server.state()["history"]), 1)
        self.assertIsNone(self.server.state()["active"])


if __name__ == "__main__":
    unittest.main()
