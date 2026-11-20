"""Installation-owned TrueFoundry resources; credentials are never persisted."""
from contextlib import contextmanager
from dataclasses import replace
import fcntl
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
    import hashlib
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
                          method='PUT' if body is not None else 'GET',
                          headers={'Authorization': 'Bearer ' + token, 'User-Agent': 'secret-filter-eval/1.0',
                                   'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=25) as response:
                return json.load(response)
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


def manifests(identity, subject, upstream):
    prefix = 'sf-' + identity
    collaborators = [dict(role_id=role, subject=subject) for role in ('provider-account-manager', 'provider-account-access')]
    models = [dict(name=prefix + '-' + kind, type='provider-account/self-hosted-model', collaborators=collaborators,
                   integrations=[dict(name='scripted-model', type='integration/model/self-hosted-model',
                                      hosted_model_name='scripted-model', model_server='openai-compatible',
                                      model_types=['chat'], url=upstream)]) for kind in ('control', 'redact')]
    guardrail = dict(name=prefix+'-secrets', type='provider-account/guardrail-config-group', collaborators=collaborators,
                     integrations=[dict(name='secrets-mutate', type='integration/guardrail-config/secret-detection',
                                        operation='mutate', enforcing_strategy='enforce', priority=1,
                                        config=dict(redaction_text='***REDACTED***'))])
    policy = dict(name=prefix+'-input-policy', type='gateway-guardrails-config',
                  when=dict(target=dict(operator='or', conditions=dict(model=dict(condition='in', values=[prefix+'-redact/scripted-model'])))),
                  llm_input_guardrails=[prefix+'-secrets/secrets-mutate'], llm_output_guardrails=[],
                  mcp_tool_pre_invoke_guardrails=[], mcp_tool_post_invoke_guardrails=[])
    result = [*models, guardrail, policy]
    if any(not re.fullmatch(r'[a-z][a-z0-9-]{1,30}[a-z0-9]', item['name']) for item in result):
        raise RuntimeError('Generated TrueFoundry resource names must contain 3–32 lowercase letters, digits, or hyphens.')
    return result


def provision(host, token, identity, upstream):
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
    desired = manifests(identity, kind + ':' + slug, upstream)
    rows = api(host, token, 'provider-accounts')
    rows = rows if isinstance(rows, list) else rows['data']
    policies = api(host, token, 'llm-gateway/config/gateway-guardrails-config/instances')
    policies = policies if isinstance(policies, list) else policies['data']
    existing = {r['name']: r['manifest'] for r in rows}
    existing.update({r['manifest']['name']: r['manifest'] for r in policies})
    for manifest in desired:
        old = existing.get(manifest['name'])
        if old:
            if 'collaborators' in old:
                manifest['collaborators'] = old['collaborators']
            normalized = json.loads(json.dumps(old))
            if manifest['type'] == 'provider-account/self-hosted-model':
                for item in normalized.get('integrations', []):
                    item['url'] = upstream
            if normalized != manifest:
                raise RuntimeError('Conflicting TrueFoundry resource: ' + manifest['name'] + '. No unfamiliar settings will be overwritten.')
    for manifest in desired:
        if existing.get(manifest['name']) != manifest:
            api(host, token, 'apply', dict(manifest=manifest, dryRun=True))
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
        # A gateway may retain its upstream client after a model URL is updated.
        # A new tunnel therefore needs new model identities, not a URL mutation
        # on a route whose previous tunnel has already been stopped.
        # The longest resource suffix is "-input-policy". With "sf-", this
        # leaves 16 characters for identity under the API's 32-character limit.
        connection_identity = data['installation_id'][:8] + uuid4().hex[:8]
        prefix = 'sf-' + connection_identity
        options = replace(options, control_model=prefix+'-control/scripted-model', redact_model=prefix+'-redact/scripted-model')
        args = SimpleNamespace(base_url=options.base_url, control_model=options.control_model,
                               redact_model=options.redact_model, mock_port=options.mock_port, configure_routes=False, automatic_setup=True)
        ensure_docker()
        print('Preparing this computer’s TrueFoundry connection…', flush=True)
        with managed_connection(ROOT, args) as connection:
            host = urlsplit(options.base_url)
            provision(f'{host.scheme}://{host.netloc}', token, connection_identity, connection[UPSTREAM_ENV])
            print('TrueFoundry connection ready. Starting selected experiments.', flush=True)
            yield options, connection[CONTAINER_ENV]


def assigned(options):
    with profile(options.base_url) as data:
        prefix = 'sf-' + data['installation_id']
        return replace(options, control_model=prefix+'-control/scripted-model', redact_model=prefix+'-redact/scripted-model')
