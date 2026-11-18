"""Own a Docker tunnel and prepare narrowly scoped TrueFoundry route updates."""

from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

IMAGE = 'cloudflare/cloudflared:latest'
CONTAINER_ENV = 'SECRET_FILTER_GATEWAY_CONTAINER'
UPSTREAM_ENV = 'SECRET_FILTER_GATEWAY_UPSTREAM'
EXTERNAL_ENV = 'SECRET_FILTER_EXTERNAL_GATEWAY'


def docker(*args, check=True):
    result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=90)
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or 'Docker command failed.')
    return result


def ensure_docker():
    if not shutil.which('docker'):
        raise RuntimeError('Install Docker Desktop before starting the workbench.')
    if docker('version', '--format', '{{.Server.Version}}', check=False).returncode == 0:
        return
    if sys.platform == 'darwin' and Path('/Applications/Docker.app').exists():
        print('Starting Docker Desktop…', flush=True)
        subprocess.run(['/usr/bin/open', '-a', 'Docker'], check=True)
        for _ in range(30):
            if docker('version', '--format', '{{.Server.Version}}', check=False).returncode == 0:
                return
            time.sleep(2)
    raise RuntimeError('Start Docker Desktop/the Docker daemon, then retry.')


def credentials():
    """Prefer an explicit PAT; otherwise use the installed CLI's normal session."""
    stored = Path.home() / '.truefoundry' / 'credentials.json'
    data = json.loads(stored.read_text()) if stored.exists() else {}
    token = os.environ.get('TRUEFOUNDRY_API_KEY') or os.environ.get('TFY_API_KEY')
    if not token:
        try:
            from truefoundry.common.credential_provider import FileCredentialProvider
            provider = FileCredentialProvider()
            return provider.tfy_host.rstrip('/'), provider.token.access_token
        except ImportError:
            # tfy may live in a different Python environment from this launcher.
            # Ask its own interpreter to perform the normal session refresh.
            executable = shutil.which('tfy')
            if executable and Path(executable).parent.name == 'shims' and shutil.which('pyenv'):
                found = subprocess.run(['pyenv', 'which', 'tfy'], capture_output=True, text=True, timeout=10)
                if found.returncode == 0:
                    executable = found.stdout.strip()
            prefix = Path(executable).read_bytes()[:256].decode('utf-8', errors='replace') if executable else ''
            first = prefix.splitlines()[0] if prefix else ''
            if first.startswith('#!') and 'python' in first:
                bridge = ('import json; from truefoundry.common.credential_provider import FileCredentialProvider; '
                          'p=FileCredentialProvider(); print(json.dumps({"host":p.tfy_host,"token":p.token.access_token}))')
                refreshed = subprocess.run([*shlex.split(first[2:]), '-c', bridge],
                                           capture_output=True, text=True, timeout=30)
                if refreshed.returncode:
                    raise RuntimeError('Your TrueFoundry CLI login could not be refreshed. Run tfy login --host YOUR_CONTROL_PLANE_URL and retry.')
                result = json.loads(refreshed.stdout.strip().splitlines()[-1])
                return result['host'].rstrip('/'), result['token']
            token = data.get('access_token')
        except Exception:
            raise RuntimeError('Your TrueFoundry CLI session expired. Run tfy login --host YOUR_CONTROL_PLANE_URL and retry.') from None
    if not token:
        raise RuntimeError('Run tfy login --host YOUR_CONTROL_PLANE_URL, or set TRUEFOUNDRY_API_KEY in your terminal.')
    return data.get('host', '').rstrip('/'), token


def read_accounts(host, token):
    request = Request(host + '/api/svc/v1/provider-accounts',
                      headers={'Authorization': 'Bearer ' + token, 'User-Agent': 'secret-filter-eval/1.0'})
    try:
        with urlopen(request, timeout=20) as response:
            data = json.load(response)
    except HTTPError as error:
        raise RuntimeError(f'TrueFoundry account lookup returned HTTP {error.code}. Check tfy login and model-account management access.') from None
    except URLError:
        raise RuntimeError('Cannot reach the TrueFoundry control plane.') from None
    rows = data if isinstance(data, list) else data.get('data', [])
    if not isinstance(rows, list):
        raise RuntimeError('Unexpected provider-account response; no routes were changed.')
    return rows


def route_plan(accounts, routes, upstream):
    """Preserve manifests; edit only the URL of explicitly selected scripted models."""
    parsed = urlsplit(upstream)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise RuntimeError('The tunnel must provide an HTTPS URL without credentials, query, or fragment.')
    plans = {}
    for route in routes:
        if route.count('/') != 1:
            raise RuntimeError('Managed setup requires direct provider-account/model routes.')
        account_name, model_name = route.split('/')
        matches = [row for row in accounts if row.get('name') == account_name]
        if len(matches) != 1:
            raise RuntimeError(f'Create the self-hosted account {account_name} in TrueFoundry first.')
        manifest = plans.setdefault(account_name, deepcopy(matches[0]['manifest']))
        if manifest.get('type') != 'provider-account/self-hosted-model':
            raise RuntimeError(f'{account_name} is not a self-hosted mock account; no automatic update is allowed.')
        models = [item for item in manifest.get('integrations', []) if item.get('name') == model_name]
        if len(models) != 1 or models[0].get('hosted_model_name') != 'scripted-model' or models[0].get('model_server') != 'openai-compatible':
            raise RuntimeError(f'{route} must identify the scripted-model OpenAI-compatible mock.')
        if any(item.get('auth_data') for item in manifest.get('integrations', [])):
            raise RuntimeError('Managed setup will not export authentication data. Use mock accounts without upstream credentials.')
        models[0]['url'] = upstream.rstrip('/') + '/v1'
    return plans


def configure_routes(host, token, routes, upstream, output):
    if not shutil.which('tfy'):
        raise RuntimeError('Install the TrueFoundry CLI and run tfy login before using --configure-routes.')
    plans = route_plan(read_accounts(host, token), routes, upstream)
    files = []
    for name, manifest in plans.items():
        # JSON is valid YAML; these mock manifests deliberately contain no credentials.
        path = output / (name + '.yaml')
        path.write_text(json.dumps(manifest, indent=2) + '\n')
        files.extend(['-f', str(path)])
    command = ['tfy', 'apply', *files]
    environment = {**os.environ, 'TFY_HOST': host, 'TFY_API_KEY': token, 'TFY_DEBUG': '0'}
    subprocess.run([*command, '--dry-run', '--show-diff'], check=True, env=environment)
    subprocess.run(command, check=True, env=environment)
    # Verify the persisted targets instead of assuming a successful apply updated them.
    saved = read_accounts(host, token)
    expected = route_plan(saved, routes, upstream)
    for row in saved:
        if row.get('name') in expected and row.get('manifest') != expected[row['name']]:
            raise RuntimeError('TrueFoundry did not retain the requested upstream URLs. Check the generated manifests.')


def check_connection(options):
    """Check this launcher owns the selected upstreams before starting a browser run."""
    name = os.environ.get(CONTAINER_ENV)
    if not name:
        if os.environ.get(EXTERNAL_ENV) == '1':
            return  # Operator explicitly maintains an independent connection.
        raise RuntimeError('This workbench has no TrueFoundry connection. Restart it on this computer with '
                           'python3 scripts/start-workbench.py --truefoundry --configure-routes. '
                           'Keep that terminal open. Only one computer can use this route pair at a time.')
    running = docker('inspect', '--format', '{{.State.Running}}', name, check=False)
    if running.returncode or running.stdout.strip() != 'true':
        raise RuntimeError('The TrueFoundry tunnel stopped. Restart scripts/start-workbench.py --truefoundry --configure-routes.')
    upstream = os.environ.get(UPSTREAM_ENV)
    if not upstream:
        raise RuntimeError('Restart the managed launcher to load its TrueFoundry connection settings.')
    host, token = credentials()
    gateway = urlsplit(options.base_url)
    if host and host != f'{gateway.scheme}://{gateway.netloc}':
        raise RuntimeError('The TrueFoundry CLI login and selected gateway belong to different control planes.')
    host = host or f'{gateway.scheme}://{gateway.netloc}'
    rows = read_accounts(host, token)
    for route in (options.control_model, options.redact_model):
        account, model = route.split('/')
        targets = [item.get('url') for row in rows if row.get('name') == account
                   for item in row.get('manifest', {}).get('integrations', []) if item.get('name') == model]
        if targets != [upstream]:
            raise RuntimeError(f'{route} no longer points to this computer’s tunnel. Another launcher may have changed '
                               'the shared route. Stop the other launcher, then restart this one with --truefoundry '
                               '--configure-routes, or use a separate preconfigured route pair.')


@contextmanager
def managed_connection(root, args):
    if not 1 <= args.mock_port <= 65535:
        raise RuntimeError('Mock port must be between 1 and 65535.')
    routes = [args.control_model, args.redact_model]
    if routes[0] == routes[1]:
        raise RuntimeError('Control and protected model routes must be different.')
    host, token = credentials() if args.configure_routes else ('', '')
    base = args.base_url or (host + '/api/llm' if host else '')
    if not base:
        raise RuntimeError('Set TRUEFOUNDRY_BASE_URL or provide --base-url.')
    url = urlsplit(base)
    if url.scheme not in ('https', 'http') or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise RuntimeError('Enter a gateway base URL without credentials, query, or fragment.')
    if args.configure_routes and not host:
        host = f'{url.scheme}://{url.netloc}'
    output = root / 'output' / 'frameworks' / 'truefoundry' / ('connection-' + uuid4().hex[:12])
    output.mkdir(parents=True)
    name = 'secret-filter-connection-' + uuid4().hex[:12]
    if docker('image', 'inspect', IMAGE, check=False).returncode:
        print('Downloading the official Cloudflare tunnel container…', flush=True)
        subprocess.run(['docker', 'pull', IMAGE], check=True)
    # The mock worker shares this network namespace. No host.docker.internal,
    # Linux host networking, or host-installed cloudflared is required.
    try:
        docker('run', '-d', '--rm', '--init', '--name', name,
               '--label', 'secret-filter.connection=true', '--read-only',
               '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
               '--publish', f'127.0.0.1:{args.mock_port}:{args.mock_port}',
               IMAGE, 'tunnel', '--no-autoupdate', '--protocol', 'http2',
               '--url', f'http://127.0.0.1:{args.mock_port}')
        origin = None
        for _ in range(60):
            logs = docker('logs', name, check=False)
            text = logs.stdout + logs.stderr
            match = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', text)
            if match and 'Registered tunnel connection' in text:
                origin = match.group(0)
                break
            if docker('inspect', '--format', '{{.State.Running}}', name, check=False).stdout.strip() != 'true':
                raise RuntimeError('The tunnel container stopped. Inspect docker logs ' + name)
            time.sleep(1)
        if not origin:
            raise RuntimeError('The tunnel did not connect within 60 seconds. Check outbound Cloudflare connectivity.')
        state = dict(container=name, tunnel_url=origin, upstream_url=origin + '/v1', mock_port=args.mock_port,
                     gateway_base_url=base, routes=routes, configured=False,
                     image=docker('inspect', '--format', '{{.Image}}', name).stdout.strip())
        (output / 'connection.json').write_text(json.dumps(state, indent=2) + '\n')
        print('TrueFoundry mock upstream:', origin + '/v1', flush=True)
        if args.configure_routes:
            configure_routes(host, token, routes, origin, output)
            state['configured'] = True
        elif not getattr(args, 'automatic_setup', False):
            print('Set BOTH TrueFoundry mock model URLs to this upstream before running. Use --configure-routes to automate that step.', flush=True)
        (output / 'connection.json').write_text(json.dumps(state, indent=2) + '\n')
        environment = {CONTAINER_ENV: name, UPSTREAM_ENV: origin + '/v1', 'TRUEFOUNDRY_BASE_URL': base,
                       'TRUEFOUNDRY_CONTROL_MODEL': routes[0], 'TRUEFOUNDRY_REDACT_MODEL': routes[1],
                       'TRUEFOUNDRY_MOCK_PORT': str(args.mock_port)}
        # PATs stay outside Docker arguments and connection files. The browser
        # still accepts a PAT per run, or uses a terminal-configured server PAT.
        yield environment
    finally:
        token = ''
        docker('stop', '--time', '5', name, check=False)
