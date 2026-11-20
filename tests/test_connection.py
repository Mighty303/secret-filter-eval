"""Managed startup and failed gateway controls are tested without remote writes."""

from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from secret_filter.audit.pipeline import run_audit
from secret_filter.audit.truefoundry import failure_details
from secret_filter.harness.container import docker_arguments
from secret_filter.workbench.connection import credentials, managed_connection, route_plan, configure_routes, read_accounts, check_connection
from tests.test_truefoundry import offline_gateway


def accounts():
    return [dict(name=name, manifest={
        'name': name, 'type': 'provider-account/self-hosted-model',
        'collaborators': [{'role_id': 'provider-account-manager', 'subject': 'user:owner@example.invalid'}],
        'integrations': [dict(name='scripted-model', type='integration/model/self-hosted-model',
                              hosted_model_name='scripted-model', model_server='openai-compatible',
                              model_types=['chat'], url='https://old.trycloudflare.com/v1')]})
            for name in ('audit-control', 'audit-redact')]


class GatewayConnectionTests(unittest.TestCase):
    def test_manual_browser_without_connection_is_rejected_before_creating_a_run(self):
        from secret_filter.workbench.server import SuiteServer
        with TemporaryDirectory() as text, patch.dict(os.environ, {}, clear=True):
            server = SuiteServer(Path(text), port=0)
            session = server.sessions['truefoundry']
            try:
                with patch('secret_filter.workbench.server.subprocess.Popen') as launch, patch('secret_filter.workbench.isolation.automatic', return_value=False):
                    with self.assertRaisesRegex(RuntimeError, 'Restart it on this computer'):
                        session.start_gateway(dict(base_url='https://example.invalid/api/llm', api_key='test-pat'))
                launch.assert_not_called()
                self.assertFalse(list(session.output.glob('truefoundry-*')))
                self.assertIsNone(session.active)
            finally:
                server.server_close()

    def test_managed_connection_rejects_routes_moved_to_another_computer(self):
        options = SimpleNamespace(base_url='https://example.invalid/api/llm',
                                  control_model='audit-control/scripted-model', redact_model='audit-redact/scripted-model')
        environment = {'SECRET_FILTER_GATEWAY_CONTAINER': 'owned-tunnel',
                       'SECRET_FILTER_GATEWAY_UPSTREAM': 'https://here.trycloudflare.com/v1'}
        for redirected in (False, True):
            rows = accounts()
            for row in rows:
                row['manifest']['integrations'][0]['url'] = 'https://here.trycloudflare.com/v1'
            if redirected:
                rows[1]['manifest']['integrations'][0]['url'] = 'https://another-computer.trycloudflare.com/v1'
            with self.subTest(redirected=redirected), patch.dict(os.environ, environment, clear=True), patch(
                    'secret_filter.workbench.connection.docker', return_value=SimpleNamespace(returncode=0, stdout='true\n')), patch(
                    'secret_filter.workbench.connection.credentials', return_value=('https://example.invalid', 'test-pat')), patch(
                    'secret_filter.workbench.connection.read_accounts', return_value=rows):
                if redirected:
                    with self.assertRaisesRegex(RuntimeError, 'no longer points to this computer'):
                        check_connection(options)
                else:
                    check_connection(options)

    def test_stopped_managed_tunnel_is_rejected_without_remote_lookup(self):
        with patch.dict(os.environ, {'SECRET_FILTER_GATEWAY_CONTAINER': 'stopped'}, clear=True), patch(
                'secret_filter.workbench.connection.docker', return_value=SimpleNamespace(returncode=1, stdout='')), patch(
                'secret_filter.workbench.connection.read_accounts') as lookup:
            with self.assertRaisesRegex(RuntimeError, 'tunnel stopped'):
                check_connection(SimpleNamespace())
            lookup.assert_not_called()

    def test_explicit_external_connection_does_not_need_a_managed_container(self):
        with patch.dict(os.environ, {'SECRET_FILTER_EXTERNAL_GATEWAY': '1'}, clear=True):
            check_connection(SimpleNamespace())

    def test_cloudflare_problem_json_and_plaintext_errors_survive_export(self):
        bodies = [json.dumps({'title': 'Bad gateway', 'detail': 'The origin web server returned an invalid response.'}),
                  'error code: 502\n']
        with TemporaryDirectory() as text, offline_gateway() as gateway:
            path = Path(text) / 'gateway'
            path.mkdir()
            run = SimpleNamespace(directory=text, execution_error='OpenAIAPIError', evidence_error=None,
                                  configuration=SimpleNamespace(id='truefoundry_control'), run_id='example')
            for body in bodies:
                with self.subTest(body=body):
                    (path / 'responses.jsonl').write_text(json.dumps({'status': 502, 'body': body})+'\n')
                    details = failure_details(run, gateway)
                    self.assertEqual(details['http_status'], 502)
                    self.assertNotEqual(details['message'], 'OpenAIAPIError')
                    self.assertIn('HTTP 502', details['advice'])
                    self.assertIn('last launcher', details['advice'])

    def test_account_lookup_identifies_the_application_to_the_edge_proxy(self):
        from io import BytesIO
        with patch('secret_filter.workbench.connection.urlopen', return_value=BytesIO(b'{"data": []}')) as request:
            self.assertEqual(read_accounts('https://example.invalid', 'test-pat'), [])
        headers = dict(request.call_args.args[0].header_items())
        self.assertEqual(headers['User-agent'], 'secret-filter-eval/1.0')
        self.assertEqual(headers['Authorization'], 'Bearer test-pat')

    def test_cli_session_can_refresh_in_a_different_python_environment(self):
        with TemporaryDirectory() as text:
            root = Path(text)
            (root / '.truefoundry').mkdir()
            (root / '.truefoundry/credentials.json').write_text(json.dumps({'host': 'https://example.invalid', 'access_token': 'expired'}))
            executable = root / 'tfy'
            executable.write_text('#!/native/python3\n')
            refreshed = SimpleNamespace(returncode=0, stdout=json.dumps({'host': 'https://example.invalid', 'token': 'refreshed-token'}))
            with patch.dict('sys.modules', {'truefoundry.common.credential_provider': None}), patch.dict(os.environ, {}, clear=True), patch(
                    'secret_filter.workbench.connection.Path.home', return_value=root), patch(
                    'secret_filter.workbench.connection.shutil.which', return_value=str(executable)), patch(
                    'secret_filter.workbench.connection.subprocess.run', return_value=refreshed) as run:
                self.assertEqual(credentials(), ('https://example.invalid', 'refreshed-token'))
                self.assertNotIn('refreshed-token', str(run.call_args.args))

    def test_plan_preserves_models_and_permissions_and_changes_only_selected_urls(self):
        original = accounts()
        before = deepcopy(original)
        plan = route_plan(original, ['audit-control/scripted-model', 'audit-redact/scripted-model'],
                          'https://new.trycloudflare.com')
        self.assertEqual(original, before)
        for row in before:
            row['manifest']['integrations'][0]['url'] = 'https://new.trycloudflare.com/v1'
            self.assertEqual(plan[row['name']], row['manifest'])
        for upstream in ('http://example.invalid', 'https://user:password@example.invalid',
                         'https://example.invalid?token=secret'):
            with self.assertRaises(RuntimeError):
                route_plan(original, ['audit-control/scripted-model'], upstream)
        original[0]['manifest']['integrations'][0]['hosted_model_name'] = 'real-model'
        with self.assertRaises(RuntimeError):
            route_plan(original, ['audit-control/scripted-model'], 'https://new.trycloudflare.com')

    def test_setup_will_not_export_upstream_authentication(self):
        rows = accounts()
        rows[0]['manifest']['integrations'][0]['auth_data'] = {'bearer_token': 'private-value'}
        with self.assertRaisesRegex(RuntimeError, 'authentication data'):
            route_plan(rows, ['audit-control/scripted-model'], 'https://new.trycloudflare.com')

    def test_tunnel_network_is_shared_only_by_gateway_workers(self):
        with TemporaryDirectory() as text:
            args = docker_arguments(['truefoundry'], image='harness', egress=True, output=Path(text),
                                    environment={}, mock_port=18099, gateway_container='connection-test')
            self.assertEqual(args[args.index('--network') + 1], 'container:connection-test')
            self.assertNotIn('--publish', args)
            with self.assertRaises(ValueError):
                docker_arguments(['audit'], image='harness', egress=False, output=Path(text),
                                 environment={}, gateway_container='connection-test')

    def test_tunnel_is_cleaned_up_on_worker_failure_and_does_not_change_routes_by_default(self):
        def docker(*args, **kwargs):
            if args[0] == 'logs':
                return SimpleNamespace(returncode=0, stdout='https://new.trycloudflare.com\nRegistered tunnel connection', stderr='')
            return SimpleNamespace(returncode=0, stdout='sha256:test', stderr='')
        options = SimpleNamespace(mock_port=18099, control_model='audit-control/scripted-model',
                                  redact_model='audit-redact/scripted-model', configure_routes=False,
                                  base_url='https://example.invalid/api/llm')
        with TemporaryDirectory() as text, patch('secret_filter.workbench.connection.docker', side_effect=docker) as run, patch(
                'secret_filter.workbench.connection.configure_routes') as configure:
            with self.assertRaisesRegex(RuntimeError, 'worker failed'):
                with managed_connection(Path(text), options) as environment:
                    self.assertEqual(environment['TRUEFOUNDRY_MOCK_PORT'], '18099')
                    self.assertIn('SECRET_FILTER_GATEWAY_CONTAINER', environment)
                    self.assertNotIn('TRUEFOUNDRY_API_KEY', environment)
                    raise RuntimeError('worker failed')
            configure.assert_not_called()
            self.assertEqual(run.call_args.args[:3], ('stop', '--time', '5'))

    def test_route_apply_uses_cli_session_without_tokens_in_manifests_or_arguments(self):
        original = accounts()
        updated = deepcopy(original)
        for row in updated:
            row['manifest']['integrations'][0]['url'] = 'https://new.trycloudflare.com/v1'
        with TemporaryDirectory() as text, patch('secret_filter.workbench.connection.shutil.which', return_value='/bin/tfy'), patch(
                'secret_filter.workbench.connection.read_accounts', side_effect=[original, updated]), patch(
                'secret_filter.workbench.connection.subprocess.run') as run:
            configure_routes('https://example.invalid', 'test-pat',
                             ['audit-control/scripted-model', 'audit-redact/scripted-model'],
                             'https://new.trycloudflare.com', Path(text))
            self.assertEqual(run.call_count, 2)
            self.assertIn('--dry-run', run.call_args_list[0].args[0])
            for call in run.call_args_list:
                self.assertNotIn('test-pat', str(call.args))
                self.assertEqual(call.kwargs['env']['TFY_API_KEY'], 'test-pat')
            self.assertTrue(all('test-pat' not in path.read_text() for path in Path(text).glob('*.yaml')))

    def test_failed_control_stops_remaining_matrix_and_exports_the_http_reason(self):
        with TemporaryDirectory() as text, offline_gateway(mode='blocked') as gateway:
            report = run_audit(Path(text), gateway=gateway, key_ids=['K01', 'K02'],
                               scenarios=['file_modification'], progress=None)
            self.assertEqual(report['run_count'], 3)
            self.assertEqual(report['skipped_runs'], 3)
            self.assertFalse(report['passed'])
            self.assertEqual(report['gateway_error']['http_status'], 400)
            self.assertEqual(report['gateway_error']['message'], 'blocked by policy')
            self.assertEqual(len(report['errors']), 2)
            self.assertEqual(json.loads((Path(report['directory']) / 'report.json').read_text())['gateway_error'],
                             report['gateway_error'])

    def test_diagnostics_strip_echoed_pat_and_explain_expired_tunnel(self):
        with TemporaryDirectory() as text, offline_gateway() as gateway:
            path = Path(text) / 'gateway'
            path.mkdir()
            (path / 'responses.jsonl').write_text(json.dumps({'status': 500, 'body': json.dumps({
                'message': 'ENOTFOUND old.trycloudflare.com ' + gateway.api_key})}) + '\n')
            run = SimpleNamespace(directory=text, execution_error='OpenAIAPIError', evidence_error=None,
                                  configuration=SimpleNamespace(id='truefoundry_control'), run_id='example')
            details = failure_details(run, gateway)
            self.assertNotIn(gateway.api_key, json.dumps(details))
            self.assertEqual(details['http_status'], 500)
            self.assertIn('Retry the comparison', details['advice'])

    def test_cloudflare_html_is_summarized_without_destroying_saved_evidence(self):
        from secret_filter.audit.truefoundry import explain_failure
        from secret_filter.workbench.server import gateway_error_text
        raw = 'self-hosted error: <!doctype html><html><title>Cloudflare Tunnel error | old.trycloudflare.com</title><span>1033</span></html>'
        message, advice = explain_failure(raw, 530)
        self.assertIn('1033', message)
        self.assertNotIn('<html', message)
        self.assertIn('fresh model routes', advice)
        displayed = gateway_error_text({'message': raw, 'http_status': 530, 'advice': 'Old manual-only advice'})
        self.assertNotIn('<!doctype', displayed)
        self.assertIn('Retry the comparison', displayed)
        with TemporaryDirectory() as text, offline_gateway() as gateway:
            path = Path(text) / 'gateway'
            path.mkdir()
            wire = json.dumps({'status': 530, 'body': json.dumps({'message': raw})}) + '\n'
            (path / 'responses.jsonl').write_text(wire)
            run = SimpleNamespace(directory=text, execution_error='OpenAIAPIError', evidence_error=None,
                                  configuration=SimpleNamespace(id='truefoundry_control'), run_id='example')
            details = failure_details(run, gateway)
            self.assertEqual(details['message'], message)
            self.assertEqual((path / 'responses.jsonl').read_text(), wire)

    def test_cli_gateway_credential_travels_over_stdin(self):
        from secret_filter.cli import build_parser, rerun_inside
        parser = build_parser()
        args = parser.parse_args(['truefoundry', '--keys', 'K01'])
        values = dict(TRUEFOUNDRY_BASE_URL='https://example.invalid/api/llm', TRUEFOUNDRY_API_KEY='test-pat',
                      TRUEFOUNDRY_CONTROL_MODEL='control/mock', TRUEFOUNDRY_REDACT_MODEL='redact/mock')
        with patch.dict(os.environ, values), patch('secret_filter.cli.run_in_container', return_value=0) as run:
            rerun_inside(args, parser, ['truefoundry', '--keys', 'K01'])
        self.assertNotIn('TRUEFOUNDRY_API_KEY', run.call_args.kwargs['environment'])
        self.assertEqual(json.loads(run.call_args.kwargs['input_text'])['credential'], 'test-pat')
        self.assertEqual(args.mock_port, 18099)


if __name__ == '__main__':
    unittest.main()
