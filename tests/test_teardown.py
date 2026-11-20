"""Run ownership, reverse dependency cleanup, and interruption recovery."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from secret_filter.workbench.connection import CONTAINER_ENV, UPSTREAM_ENV
from secret_filter.workbench.gateway import GatewayOptions
from secret_filter.workbench.isolation import (api, cleanup_path, connected, manifests,
                                               profile, provision)


class ControlPlane:
    def __init__(self):
        self.stored = {}
        self.deleted = []
        self.fail_policy = False
        self.fail_cleanup = False

    def api(self, host, token, path, body=None):
        if path == 'session':
            return {'identity': {'subject': {'type': 'user', 'slug': 'owner'}}}
        if path == 'provider-accounts':
            return [{'name': name, 'manifest': json.loads(json.dumps(m))}
                    for name, m in self.stored.items() if m['type'].startswith('provider-account/')]
        if path.endswith('/instances'):
            return [{'manifest': json.loads(json.dumps(m))} for m in self.stored.values()
                    if m['type'] == 'gateway-guardrails-config']
        manifest = body['manifest']
        name = manifest['name']
        if path == 'delete':
            if self.fail_cleanup:
                raise RuntimeError('Cleanup temporarily unavailable')
            for other in self.stored.values():
                if other['type'] == 'gateway-guardrails-config' and other['name'] != name:
                    if (name + '/secrets-mutate') in other.get('llm_input_guardrails', []):
                        raise AssertionError('Guardrail removed before its policy')
                    targets = other.get('when', {}).get('target', {}).get('conditions', {}).get('model', {}).get('values', [])
                    if (name + '/scripted-model') in targets:
                        raise AssertionError('Model removed before policy restoration')
            self.deleted.append(name)
            del self.stored[name]
            return {}
        if path != 'apply':
            raise AssertionError(path)
        if self.fail_policy and manifest['type'] == 'gateway-guardrails-config':
            raise RuntimeError('Policy setup failed')
        if not body['dryRun']:
            self.stored[name] = json.loads(json.dumps(manifest))
        return {}


class TeardownTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.plane = ControlPlane()
        self.tunnels = []
        self.closed = []

        @contextmanager
        def tunnel(root, args):
            name = 'tunnel-' + str(len(self.tunnels) + 1)
            self.tunnels.append(name)
            try:
                yield {CONTAINER_ENV: name, UPSTREAM_ENV: f'https://{name}.trycloudflare.com/v1'}
            finally:
                self.closed.append(name)

        for mocked in (patch.dict(os.environ, {'SECRET_FILTER_PROFILE_DIR': str(self.root)}),
                       patch('secret_filter.workbench.isolation.ensure_docker'),
                       patch('secret_filter.workbench.isolation.managed_connection', tunnel),
                       patch('secret_filter.workbench.isolation.api', side_effect=self.plane.api)):
            mocked.start()
            self.addCleanup(mocked.stop)
        self.options = GatewayOptions.parse({'base_url': 'https://example.invalid/api/llm'}, 'private-token')

    def test_success_removes_only_created_resources_and_keeps_saved_evidence(self):
        unrelated = {'name': 'other-policy', 'type': 'gateway-guardrails-config', 'llm_input_guardrails': []}
        self.plane.stored[unrelated['name']] = unrelated
        evidence = self.root / 'saved-requests.jsonl'
        evidence.write_bytes(b'{"observed":"wire evidence"}\n')
        with connected(self.options, 'private-token'):
            self.assertEqual(len(self.plane.stored), 5)
            journal = cleanup_path(self.options.base_url)
            self.assertEqual(len(json.loads(journal.read_text())['operations']), 4)
            self.assertNotIn('private-token', journal.read_text())
        self.assertEqual(self.plane.stored, {'other-policy': unrelated})
        self.assertTrue(self.plane.deleted[0].endswith('-input-policy'))
        self.assertTrue(self.plane.deleted[1].endswith('-secrets'))
        self.assertEqual(self.closed, self.tunnels)
        self.assertFalse(cleanup_path(self.options.base_url).exists())
        self.assertEqual(evidence.read_bytes(), b'{"observed":"wire evidence"}\n')

    def test_worker_failure_and_cancellation_still_teardown(self):
        for failure in (RuntimeError('worker failed'), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                with self.assertRaises(type(failure)):
                    with connected(self.options, 'private-token'):
                        raise failure
                self.assertEqual(self.plane.stored, {})
                self.assertFalse(cleanup_path(self.options.base_url).exists())
        self.assertEqual(self.closed, self.tunnels)

    def test_partial_setup_failure_rolls_back_accounts_created_before_the_error(self):
        self.plane.fail_policy = True
        with self.assertRaisesRegex(RuntimeError, 'Policy setup failed'):
            with connected(self.options, 'private-token'):
                self.fail('Setup should not finish')
        self.assertEqual(self.plane.stored, {})
        self.assertEqual(len(self.plane.deleted), 3)
        self.assertEqual(self.closed, self.tunnels)

    def test_borrowed_policy_is_restored_and_not_deleted(self):
        with profile(self.options.base_url) as data:
            installation = data['installation_id']
        initial = manifests(installation, 'user:owner', 'https://existing.invalid/v1')
        for manifest in initial:
            self.plane.stored[manifest['name']] = json.loads(json.dumps(manifest))
        before = json.loads(json.dumps(self.plane.stored))
        for _ in range(2):
            with connected(self.options, 'private-token'):
                policy = self.plane.stored['sf-' + installation + '-input-policy']
                self.assertEqual(len(policy['when']['target']['conditions']['model']['values']), 2)
            self.assertEqual(self.plane.stored, before)
        self.assertEqual(len(self.plane.deleted), 4)  # Two temporary model accounts per run.
        self.assertTrue(all(name.endswith(('-control', '-redact')) for name in self.plane.deleted))

    def test_cleanup_failure_retains_journal_for_the_next_authenticated_start(self):
        self.plane.fail_cleanup = True
        with self.assertRaisesRegex(RuntimeError, 'cleanup is pending'):
            with connected(self.options, 'private-token'):
                pass
        journal = cleanup_path(self.options.base_url)
        self.assertTrue(journal.exists())
        self.assertEqual(len(self.plane.stored), 4)
        self.assertEqual(self.closed, self.tunnels)
        self.plane.fail_cleanup = False
        with connected(self.options, 'private-token'):
            self.assertEqual(len(self.plane.stored), 4)  # Prior run was removed first.
        self.assertEqual(self.plane.stored, {})
        self.assertFalse(journal.exists())

    def test_a_killed_process_is_recovered_using_its_recorded_changes(self):
        with profile(self.options.base_url) as data:
            identity = data['installation_id']
            provision('https://example.invalid', 'private-token', identity, 'https://dead.invalid/v1',
                      journal=cleanup_path(self.options.base_url))
        previous = set(self.plane.stored)
        self.assertEqual(len(previous), 4)
        with connected(self.options, 'private-token'):
            self.assertTrue(previous.issubset(self.plane.deleted))
            previous_models = {name for name in previous if name.endswith(('-control', '-redact'))}
            self.assertTrue(previous_models.isdisjoint(self.plane.stored))
        self.assertEqual(self.plane.stored, {})

    def test_independently_changed_resources_are_left_untouched(self):
        with self.assertRaisesRegex(RuntimeError, 'resource changed'):
            with connected(self.options, 'private-token'):
                policy = next(m for m in self.plane.stored.values() if m['type'] == 'gateway-guardrails-config')
                policy['llm_output_guardrails'] = ['other/output-check']
        self.assertEqual(self.plane.deleted, [])
        self.assertEqual(len(self.plane.stored), 4)
        self.assertTrue(cleanup_path(self.options.base_url).exists())
        self.assertEqual(self.closed, self.tunnels)

    def test_delete_uses_the_official_manifest_endpoint_without_a_cli(self):
        from io import BytesIO
        with patch('secret_filter.workbench.isolation.api', new=api), patch(
                'secret_filter.workbench.isolation.urlopen', return_value=BytesIO(b'{}')) as request:
            api('https://example.invalid', 'private-token', 'delete',
                {'manifest': {'name': 'owned-model', 'type': 'provider-account/self-hosted-model'}})
        sent = request.call_args.args[0]
        self.assertEqual(sent.get_method(), 'POST')
        self.assertEqual(sent.full_url, 'https://example.invalid/api/svc/v1/delete')
        self.assertNotIn('private-token', sent.data.decode())


if __name__ == '__main__':
    unittest.main()
