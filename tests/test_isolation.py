"""Installation persistence, ownership and dependency ordering."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from secret_filter.workbench.isolation import profile, manifests, provision

class IsolationTests(unittest.TestCase):
    def test_each_new_tunnel_uses_new_routes_without_replacing_the_installation(self):
        from contextlib import contextmanager
        from secret_filter.workbench.gateway import GatewayOptions
        from secret_filter.workbench.isolation import connected
        from secret_filter.workbench.connection import CONTAINER_ENV, UPSTREAM_ENV

        provisioned, routes = [], []

        @contextmanager
        def tunnel(root, args):
            routes.append((args.control_model, args.redact_model))
            yield {CONTAINER_ENV: 'tunnel-' + str(len(routes)),
                   UPSTREAM_ENV: f'https://tunnel-{len(routes)}.trycloudflare.com/v1'}

        with TemporaryDirectory() as root, patch.dict(os.environ, {'SECRET_FILTER_PROFILE_DIR': root}), patch(
                'secret_filter.workbench.isolation.ensure_docker'), patch(
                'secret_filter.workbench.isolation.managed_connection', tunnel), patch(
                'secret_filter.workbench.isolation.provision', side_effect=lambda *args: provisioned.append(args)):
            options = GatewayOptions.parse({'base_url': 'https://example.invalid/api/llm'}, 'private-token')
            for index in range(2):
                with connected(options, 'private-token') as (assigned, container):
                    self.assertEqual((assigned.control_model, assigned.redact_model), routes[index])
                    self.assertEqual(container, 'tunnel-' + str(index + 1))
            profiles = list(Path(root).glob('*.json'))
            self.assertEqual(len(profiles), 1)
            installation = json.loads(profiles[0].read_text())['installation_id']
        self.assertTrue(set(routes[0]).isdisjoint(routes[1]))
        for index, (host, token, identity, upstream) in enumerate(provisioned):
            self.assertTrue(identity.startswith(installation[:8]))
            self.assertEqual(len(identity), 16)
            self.assertEqual(upstream, f'https://tunnel-{index + 1}.trycloudflare.com/v1')
            desired = manifests(identity, 'user:owner', upstream)
            self.assertTrue(all(3 <= len(item['name']) <= 32 for item in desired))
            for item in desired:
                self.assertRegex(item['name'], r'^[a-z][a-z0-9-]{1,30}[a-z0-9]$')
            self.assertEqual(desired[-1]['when']['target']['conditions']['model']['values'], [routes[index][1]])
            self.assertTrue(all(model['integrations'][0]['url'] == upstream for model in desired[:2]))

    def test_oversized_resource_names_are_rejected_before_any_apply(self):
        with self.assertRaisesRegex(RuntimeError, '3–32'):
            manifests('a' * 25, 'user:owner', 'https://one.invalid/v1')

    def test_profile_persists_and_locks_without_a_token(self):
        with TemporaryDirectory() as root, patch.dict(os.environ, {'SECRET_FILTER_PROFILE_DIR': root}):
            with profile('https://example.invalid/api/llm') as first:
                with self.assertRaisesRegex(RuntimeError, 'Another TrueFoundry run'):
                    with profile('https://example.invalid/api/llm'):
                        pass
            with profile('https://example.invalid/api/llm') as second:
                self.assertEqual(first, second)
            with profile('https://other.invalid/api/llm') as third:
                self.assertNotEqual(first['installation_id'], third['installation_id'])
            self.assertEqual(set(json.loads(next(Path(root).glob('*.json')).read_text())),
                             {'schema_version', 'installation_id', 'base_url'})

    def test_provision_orders_dependencies_and_reuses_resources(self):
        stored = {}
        calls = []
        def api(host, token, path, body=None):
            if path == 'session':
                return {'user': {'subjectType': 'user', 'subjectSlug': 'owner@example.invalid'}}
            if path == 'provider-accounts':
                return [{'name': n, 'manifest': m} for n,m in stored.items() if m['type'].startswith('provider-account/')]
            if path.endswith('/instances'):
                return [{'manifest': m} for m in stored.values() if m['type']=='gateway-guardrails-config']
            m=body['manifest'];calls.append((m['name'],body['dryRun']))
            if m['type']=='gateway-guardrails-config':
                self.assertIn('sf-abc-redact',stored)
                self.assertIn('sf-abc-secrets',stored)
            if not body['dryRun']:
                stored[m['name']] = json.loads(json.dumps(m))
            return {}
        with patch('secret_filter.workbench.isolation.api', side_effect=api):
            provision('https://example.invalid','private-token','abc','https://one.trycloudflare.com/v1')
            self.assertEqual(len(calls),8)
            calls.clear()
            provision('https://example.invalid','private-token','abc','https://two.trycloudflare.com/v1')
            self.assertEqual(len(calls),4)  # Only two model URLs change.
            stored['sf-abc-secrets']['integrations'][0]['operation']='block'
            calls.clear()
            with self.assertRaisesRegex(RuntimeError,'Conflicting'):
                provision('https://example.invalid','private-token','abc','https://three.trycloudflare.com/v1')
            self.assertEqual(calls,[])

    def test_policy_targets_only_its_redaction_model(self):
        a=manifests('aaa','user:owner','https://a.invalid/v1')
        b=manifests('bbb','user:owner','https://b.invalid/v1')
        self.assertTrue({m['name'] for m in a}.isdisjoint(m['name'] for m in b))
        self.assertEqual(a[-1]['when']['target']['conditions']['model']['values'], ['sf-aaa-redact/scripted-model'])
        self.assertEqual(a[-1]['llm_output_guardrails'], [])

    def test_worker_uses_stdin_token_and_explicit_network_without_cli_login(self):
        from contextlib import contextmanager
        from dataclasses import replace
        from secret_filter.workbench.gateway import worker_gateway
        events=[]
        @contextmanager
        def connection(options, token):
            self.assertEqual(token,'private-token')
            events.append('start')
            try:
                yield replace(options,control_model='own/control',redact_model='own/redact'),'owned-network'
            finally:
                events.append('stop')
        with TemporaryDirectory() as root, patch('secret_filter.workbench.gateway.inside_container',return_value=False), patch(
                'secret_filter.workbench.isolation.connected',connection), patch(
                'secret_filter.workbench.gateway.run_in_container',return_value=0) as run:
            worker_gateway(Path(root),dict(options=dict(base_url='https://example.invalid/api/llm',key_ids=['K10'],scenario='all'),
                                           credential='private-token',automatic_connection=True))
            self.assertEqual(run.call_args.kwargs['gateway_container'],'owned-network')
            payload=json.loads(run.call_args.kwargs['input_text'])
            self.assertEqual(payload['options']['control_model'],'own/control')
            self.assertEqual(payload['credential'],'private-token')
            self.assertNotIn('private-token',str(run.call_args.args))
            self.assertEqual(events,['start','stop'])
            self.assertTrue(all('private-token' not in f.read_text() for f in Path(root).rglob('*') if f.is_file()))

    def test_permission_error_is_sanitized_and_not_retried(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from secret_filter.workbench.isolation import api
        error=HTTPError('https://example.invalid',403,'Forbidden',{},BytesIO(b'permission denied private-token'))
        with patch('secret_filter.workbench.isolation.urlopen',side_effect=error) as request:
            with self.assertRaises(RuntimeError) as caught:
                api('https://example.invalid','private-token','apply',{})
            self.assertEqual(request.call_count,1)
            self.assertIn('403',str(caught.exception))
            self.assertNotIn('private-token',str(caught.exception))

    def test_api_key_identity_is_supported_when_user_is_null(self):
        expected = manifests('abc','virtualaccount:project-test','https://one.invalid/v1')
        rows = [{'name': m['name'], 'manifest': m} for m in expected[:-1]]
        def api(host, token, path, body=None):
            if path == 'session':
                return {'user': None, 'identity': {'subject': {'type': 'virtualaccount', 'slug': 'project-test'}}}
            if path == 'provider-accounts':
                return rows
            if path.endswith('/instances'):
                return [{'manifest': expected[-1]}]
            self.fail('Existing matching configuration should need no writes.')
        with patch('secret_filter.workbench.isolation.api', side_effect=api):
            provision('https://example.invalid','test-token','abc','https://one.invalid/v1')

    def test_session_without_identity_has_actionable_error(self):
        with patch('secret_filter.workbench.isolation.api', return_value={'user':None,'identity':None}):
            with self.assertRaisesRegex(RuntimeError, 'Enter a valid token'):
                provision('https://example.invalid','test-token','abc','https://one.invalid/v1')
