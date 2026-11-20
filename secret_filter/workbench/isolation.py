"""Installation-owned TrueFoundry resources; credentials are never persisted."""
from contextlib import contextmanager
from dataclasses import replace
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import time
from types import SimpleNamespace
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from uuid import uuid4

from secret_filter import ROOT
from secret_filter.workbench.connection import managed_connection, ensure_docker, CONTAINER_ENV, UPSTREAM_ENV


def automatic():
    return not (os.environ.get(CONTAINER_ENV) or os.environ.get('SECRET_FILTER_EXTERNAL_GATEWAY') == '1')


def profile_directory():
    return Path(os.environ.get('SECRET_FILTER_PROFILE_DIR', str(Path.home() / '.config/secret-filter')))


@contextmanager
def profile(base):
    root = profile_directory()
    root.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(base.rstrip('/').encode()).hexdigest()[:24]
    with (root / (key + '.lock')).open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another TrueFoundry run on this computer is using this gateway.') from None
        path = root / (key + '.json')
        if path.exists():
            data = json.loads(path.read_text())
            if data.get('schema_version') != 1 or data.get('base_url') != base.rstrip('/'):
                raise RuntimeError('Invalid local TrueFoundry profile.')
        else:
            data = dict(schema_version=1, installation_id=uuid4().hex[:16], base_url=base.rstrip('/'))
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(data, indent=2) + '\n')
            temporary.replace(path)
        identity = data['installation_id']
        if len(identity) != 16 or any(c not in '0123456789abcdef' for c in identity):
            raise RuntimeError('Invalid local installation identity.')
        yield data


def api(host, token, path, body=None):
    for attempt in range(3):
        request = Request(host + '/api/svc/v1/' + path,
                          data=json.dumps(body).encode() if body is not None else None,
                          method='POST' if path == 'delete' and body is not None else 'PUT' if body is not None else 'GET',
                          headers={'Authorization': 'Bearer ' + token, 'User-Agent': 'secret-filter-eval/1.0',
                                   'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=25) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except HTTPError as error:
            status = error.code
            raw = error.read().decode(errors='replace').replace(token, '[AUTH_CREDENTIAL_REMOVED]')[:2000]
            if status in (408, 429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(attempt + 1)
                continue
            raise RuntimeError(f'TrueFoundry setup HTTP {status}: {raw}') from None
        except URLError:
            if attempt < 2:
                time.sleep(attempt + 1)
                continue
            raise RuntimeError('Cannot reach TrueFoundry during connection setup.') from None


def manifests(identity, subject, upstream, *, policy_identity=None):
    prefix = 'sf-' + identity
    shared = 'sf-' + (policy_identity or identity)
    collaborators = [dict(role_id=role, subject=subject) for role in ('provider-account-manager', 'provider-account-access')]
    models = [dict(name=prefix + '-' + kind, type='provider-account/self-hosted-model', collaborators=collaborators,
                   integrations=[dict(name='scripted-model', type='integration/model/self-hosted-model',
                                      hosted_model_name='scripted-model', model_server='openai-compatible',
                                      model_types=['chat'], url=upstream)]) for kind in ('control', 'redact')]
    guardrail = dict(name=shared+'-secrets', type='provider-account/guardrail-config-group', collaborators=collaborators,
                     integrations=[dict(name='secrets-mutate', type='integration/guardrail-config/secret-detection',
                                        operation='mutate', enforcing_strategy='enforce', priority=1,
                                        config=dict(redaction_text='***REDACTED***'))])
    policy = dict(name=shared+'-input-policy', type='gateway-guardrails-config',
                  when=dict(target=dict(operator='or', conditions=dict(model=dict(condition='in', values=[prefix+'-redact/scripted-model'])))),
                  llm_input_guardrails=[shared+'-secrets/secrets-mutate'], llm_output_guardrails=[],
                  mcp_tool_pre_invoke_guardrails=[], mcp_tool_post_invoke_guardrails=[])
    result = [*models, guardrail, policy]
    if any(not re.fullmatch(r'[a-z][a-z0-9-]{1,30}[a-z0-9]', item['name']) for item in result):
        raise RuntimeError('Generated TrueFoundry resource names must contain 3–32 lowercase letters, digits, or hyphens.')
    return result


def save_cleanup(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.replace(path)


def cleanup_path(base):
    key = hashlib.sha256(base.rstrip('/').encode()).hexdigest()[:24]
    return profile_directory() / (key + '.cleanup.json')


def remote_manifests(host, token):
    accounts = api(host, token, 'provider-accounts')
    accounts = accounts if isinstance(accounts, list) else accounts['data']
    policies = api(host, token, 'llm-gateway/config/gateway-guardrails-config/instances')
    policies = policies if isinstance(policies, list) else policies['data']
    return {**{row['name']: row['manifest'] for row in accounts},
            **{row['manifest']['name']: row['manifest'] for row in policies}}


def cleanup_owned(host, token, journal):
    """Undo recorded run changes in reverse order; never sweep by age or prefix."""
    if not journal.exists():
        return
    data = json.loads(journal.read_text())
    if data.get('schema_version') != 1 or data.get('host') != host:
        raise RuntimeError('Invalid TrueFoundry cleanup record; no resources were removed.')
    while data['operations']:
        operation = data['operations'][-1]
        manifest = operation['manifest']
        current = remote_manifests(host, token).get(manifest['name'])
        previous = operation.get('previous')
        if current is not None and current != previous:
            if current != manifest:
                raise RuntimeError('TrueFoundry resource changed after this run: ' + manifest['name'] + '. Cleanup stopped without overwriting it.')
            if previous is None:
                api(host, token, 'delete', {'manifest': manifest})
            else:
                api(host, token, 'apply', {'manifest': previous, 'dryRun': True})
                api(host, token, 'apply', {'manifest': previous, 'dryRun': False})
            saved = remote_manifests(host, token).get(manifest['name'])
            if saved != previous:
                raise RuntimeError('TrueFoundry cleanup was not confirmed for ' + manifest['name'] + '. Retry with a token that can manage these resources.')
        data['operations'].pop()
        save_cleanup(journal, data)
    journal.unlink()


def provision(host, token, identity, upstream, *, policy_identity=None, journal=None):
    session = api(host, token, 'session')
    session_identity = session.get('identity') or {}
    principal = session_identity.get('subject') or {}
    user = session.get('user') or {}
    subject = user.get('subject') or {}
    kind = principal.get('type') or subject.get('subjectType') or user.get('subjectType')
    slug = principal.get('slug') or subject.get('subjectSlug') or user.get('subjectSlug')
    if not kind or not slug:
        # Session endpoints may return anonymous HTTP 200 responses for unusable tokens.
        # Probe an authenticated endpoint to expose its actual authentication/permission error.
        api(host, token, 'provider-accounts')
        raise RuntimeError('TrueFoundry did not identify this API key. Enter a valid token for this gateway with model and guardrail setup permissions.')
    rows = api(host, token, 'provider-accounts')
    rows = rows if isinstance(rows, list) else rows['data']
    policies = api(host, token, 'llm-gateway/config/gateway-guardrails-config/instances')
    policies = policies if isinstance(policies, list) else policies['data']
    existing = {r['name']: r['manifest'] for r in rows}
    existing.update({r['manifest']['name']: r['manifest'] for r in policies})
    shared_identity = policy_identity or identity
    if policy_identity and 'sf-' + policy_identity + '-input-policy' not in existing:
        # Reuse an installation-owned policy left by the earlier per-tunnel
        # scheme, including when the workspace is already at its policy quota.
        owned = re.compile(r'sf-' + re.escape(policy_identity[:8]) + r'[0-9a-f]{8}-input-policy')
        candidates = sorted(m['name'] for m in (row['manifest'] for row in policies)
                            if owned.fullmatch(m.get('name', '')))
        if candidates:
            shared_identity = candidates[0].removeprefix('sf-').removesuffix('-input-policy')
    desired = manifests(identity, kind + ':' + slug, upstream, policy_identity=shared_identity)
    pending = {'schema_version': 1, 'host': host, 'operations': []}
    for manifest in desired:
        old = existing.get(manifest['name'])
        if old:
            if 'collaborators' in old:
                manifest['collaborators'] = old['collaborators']
            normalized = json.loads(json.dumps(old))
            if manifest['type'] == 'provider-account/self-hosted-model':
                for item in normalized.get('integrations', []):
                    item['url'] = upstream
            if manifest['type'] == 'gateway-guardrails-config':
                try:
                    model = normalized['when']['target']['conditions']['model']
                    old_targets = model['values']
                    prefix = (policy_identity or identity)[:8]
                    owned_route = re.compile(r'sf-' + re.escape(prefix) + r'[0-9a-f]{8}-redact/scripted-model')
                    legacy_route = 'sf-' + (policy_identity or identity) + '-redact/scripted-model'
                    if not isinstance(old_targets, list) or not all(
                            isinstance(target, str) and (target == legacy_route or owned_route.fullmatch(target))
                            for target in old_targets):
                        raise ValueError('Unexpected policy targets')
                    targets = list(dict.fromkeys([*old_targets, *manifest['when']['target']['conditions']['model']['values']]))
                    manifest['when']['target']['conditions']['model']['values'] = targets
                    model['values'] = targets
                except (KeyError, TypeError, ValueError):
                    raise RuntimeError('Conflicting TrueFoundry policy: ' + manifest['name'] + '. Its targets were not changed.') from None
            if normalized != manifest:
                raise RuntimeError('Conflicting TrueFoundry resource: ' + manifest['name'] + '. No unfamiliar settings will be overwritten.')
    for manifest in desired:
        if existing.get(manifest['name']) != manifest:
            api(host, token, 'apply', dict(manifest=manifest, dryRun=True))
            if journal is not None:
                # Record intent before the write, so a crash after the server
                # accepts it cannot leave an untracked resource behind.
                pending['operations'].append({'manifest': manifest, 'previous': existing.get(manifest['name'])})
                save_cleanup(journal, pending)
            api(host, token, 'apply', dict(manifest=manifest, dryRun=False))
    rows = api(host, token, 'provider-accounts')
    rows = rows if isinstance(rows, list) else rows['data']
    policies = api(host, token, 'llm-gateway/config/gateway-guardrails-config/instances')
    policies = policies if isinstance(policies, list) else policies['data']
    saved = {r['name']: r['manifest'] for r in rows}
    saved.update({r['manifest']['name']: r['manifest'] for r in policies})
    if any(saved.get(m['name']) != m for m in desired):
        raise RuntimeError('TrueFoundry did not retain the complete model and redaction configuration.')


@contextmanager
def connected(options, token):
    with profile(options.base_url) as data:
        host = urlsplit(options.base_url)
        control_plane = f'{host.scheme}://{host.netloc}'
        journal = cleanup_path(options.base_url)
        cleanup_owned(control_plane, token, journal)
        # A gateway may retain its upstream client after a model URL is updated.
        # A new tunnel therefore needs new model identities, not a URL mutation
        # on a route whose previous tunnel has already been stopped.
        # Keep fresh model names, but reuse one policy and Secrets Detection
        # account per installation instead of consuming a policy per tunnel.
        connection_identity = data['installation_id'][:8] + uuid4().hex[:8]
        prefix = 'sf-' + connection_identity
        options = replace(options, control_model=prefix+'-control/scripted-model', redact_model=prefix+'-redact/scripted-model')
        args = SimpleNamespace(base_url=options.base_url, control_model=options.control_model,
                               redact_model=options.redact_model, mock_port=options.mock_port, configure_routes=False, automatic_setup=True)
        ensure_docker()
        print('Preparing this computer’s TrueFoundry connection…', flush=True)
        with managed_connection(ROOT, args) as connection:
            failure = None
            try:
                provision(control_plane, token, connection_identity, connection[UPSTREAM_ENV],
                          policy_identity=data['installation_id'], journal=journal)
                print('TrueFoundry connection ready. Starting selected experiments.', flush=True)
                yield options, connection[CONTAINER_ENV]
            except BaseException as error:
                failure = error
                raise
            finally:
                try:
                    cleanup_owned(control_plane, token, journal)
                except (RuntimeError, OSError, ValueError) as error:
                    message = 'TrueFoundry cleanup is pending and will be retried on the next authenticated start: ' + str(error).replace(token, '[AUTH_CREDENTIAL_REMOVED]')
                    if failure is not None:
                        failure.add_note(message)
                        print(message, flush=True)
                    else:
                        raise RuntimeError(message) from None


def assigned(options):
    with profile(options.base_url) as data:
        prefix = 'sf-' + data['installation_id']
        return replace(options, control_model=prefix+'-control/scripted-model', redact_model=prefix+'-redact/scripted-model')
