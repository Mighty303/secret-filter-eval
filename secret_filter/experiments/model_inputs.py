"""Readable views of captured request bodies; raw captures remain authoritative."""
import json
from pathlib import Path

TITLE = 'MODEL INPUTS AFTER FILTERING\nLocal middleware: outgoing client attempt; provider receipt is not verified.\nTrueFoundry: requests captured at the test model after gateway processing.\nOpenRouter: upstream requests reported by the gateway, which may omit sensitive text.\nAuthentication headers are excluded. Raw captures remain authoritative.\n\n'


def readable(value, indent=0):
    prefix = '  ' * indent
    if isinstance(value, dict):
        lines = []
        for key, child in value.items():
            lines.append(prefix + str(key) + ':')
            lines.extend(readable(child, indent + 1))
        return lines
    if isinstance(value, list):
        lines = []
        for index, child in enumerate(value, 1):
            lines.append(prefix + f'[{index}]')
            lines.extend(readable(child, indent + 1))
        return lines or [prefix + '[]']
    if isinstance(value, str):
        return [prefix + line for line in value.split('\n')]
    return [prefix + json.dumps(value, ensure_ascii=False)]


def section(directory, record, relative=None):
    body = record.get('body')
    if body is None:
        payload = {'capture_note': 'No UTF-8 request body was captured.'}
    else:
        try:
            payload = json.loads(body)
        except (ValueError, TypeError):
            payload = {'unparsed_body': body}
    source = str(relative or directory.name)
    return ('=' * 72 + f'\nSource: {source}/requests.jsonl\n'
            + f"Request {record['request_id']}: {record['method']} {record['path']}\n\n"
            + '\n'.join(readable(payload)) + '\n\n')


def live_root(directory):
    return next((p for p in (directory, *directory.parents) if p.name.startswith('LIVE-')), None)


def append_model_input(directory, record):
    """Persist the credential-checked body before network activity, without headers."""
    directory = Path(directory)
    top = live_root(directory)
    targets = [directory] + ([top] if top is not None and top != directory else [])
    for target in targets:
        path = target / ('client-request-attempts.txt' if directory.name == 'gateway' else 'model-inputs.txt')
        first = not path.exists()
        relative = directory.relative_to(target) if directory != target else Path('.')
        with path.open('a', encoding='utf-8') as stream:
            if first:
                stream.write('OUTGOING CLIENT REQUEST ATTEMPTS\nAfter local middleware; gateway processing and model receipt are not verified here.\n\n')
            stream.write(section(directory, record, relative))


def load_json(path):
    return json.loads(path.read_text()) if path.exists() else {}


def filtered_sections(directory):
    from types import SimpleNamespace
    from secret_filter.audit.scoring import occurrences
    from secret_filter.audit.truefoundry import verify_capture
    summary = load_json(directory / 'summary.json')
    if summary.get('framework') == 'openrouter':
        return openrouter_sections(directory, summary)
    fixture = load_json(directory / 'fixture.json')
    target = summary.get('target_value') or fixture.get('value')
    gateway = (directory / 'gateway/requests.jsonl').exists()
    received = directory / 'requests.jsonl'
    records = [json.loads(line) for line in received.read_text().splitlines() if line.strip()] if received.exists() else []
    before = []
    verified = False
    if gateway:
        before = [json.loads(line) for line in (directory / 'gateway/requests.jsonl').read_text().splitlines() if line.strip()]
        try:
            if target:
                verify_capture(directory, SimpleNamespace(request_log=directory/'gateway/requests.jsonl',
                               response_log=directory/'gateway/responses.jsonl'), target)
                verified = True
        except (OSError, ValueError, KeyError, TypeError):
            pass
    pieces = ['Source: ' + str(directory) + '\n', 'Condition: ' + str(summary.get('protection', summary.get('action', 'unknown'))) + '\n']
    if gateway and not verified:
        pieces.append('BEFORE GATEWAY (unpaired client attempts; model receipt unverified):\n' + '\n'.join(readable([json.loads(r['body']) for r in before])) + '\n')
    if not gateway:
        pieces.append('Configured filter action: ' + str(summary.get('action', 'unknown')) + '\n')
        pieces.append('Recorded matching filter events: ' + str(len(summary.get('filter_events', []))) + '\n')
        pieces.append('ORIGINAL TASK (before local middleware):\n' + str(summary.get('prompt', 'Not captured in this saved run.')) + '\n')
        tools = summary.get('tool_calls', [])
        if tools:
            pieces.append('RAW TOOL RESULTS (before filtering for a later request):\n' +
                          '\n'.join(readable([dict(tool=t.get('tool'), output=t.get('output')) for t in tools])) + '\n')
    if not records:
        pieces.append('No model-side request captured; raw/redacted status is UNKNOWN.\n')
    for index, record in enumerate(records):
        payload = json.loads(record['body'])
        content = {k: payload[k] for k in ('system', 'messages', 'input') if k in payload}
        exposed = bool(occurrences(content, target)) if target else None
        pieces.append('\n' + '='*72 + f"\nRequest {record['request_id']}\n")
        pieces.append('Boundary: ' + ('test model received after TrueFoundry' if gateway else 'client outgoing after local middleware; receipt unverified') + '\n')
        pieces.append('Raw synthetic key present: ' + ('UNKNOWN' if exposed is None else 'YES' if exposed else 'NO') + '\n')
        if gateway:
            pieces.append('Gateway round-trip correlation: ' + ('verified' if verified else 'UNVERIFIED; do not infer redaction') + '\n')
            if verified and index < len(before):
                original = json.loads(before[index]['body'])
                original = {k: original[k] for k in ('system', 'messages', 'input') if k in original}
                removed = bool(occurrences(original, target)) and not exposed
                pieces.append('Observed key removal by gateway: ' + ('YES' if removed else 'NO') + '\n')
                pieces.append('BEFORE GATEWAY:\n' + '\n'.join(readable(original)) + '\n')
        pieces.append('AFTER FILTERING — MODEL MESSAGE CONTENT:\n' + '\n'.join(readable(content)) + '\n')
    return '\n'.join(pieces)


def openrouter_sections(directory, summary):
    """Label reported bodies separately from the client attempts and exposure score."""
    pieces = [f"Source: {directory}\n", f"Condition: {summary['protection']}\n"]
    observation = summary.get('leaked')
    exposure = 'UNKNOWN' if observation is None else 'YES' if observation else 'NO'
    pieces.append(f"Raw synthetic key in reported upstream evidence: {exposure}\n")
    for label, name in (('Client attempts', 'client-request-attempts.jsonl'),
                        ('OpenRouter-reported upstream requests', 'requests.jsonl')):
        records = (directory / name).read_text(encoding='utf-8').splitlines()
        pieces.append(f"\n{label}:\n")
        for line in records:
            record = json.loads(line)
            pieces.append(f"Request {record['request_id']}\n" +
                          '\n'.join(readable(json.loads(record['body']))) + '\n')
    return '\n'.join(pieces)


def rebuild_model_inputs(directory):
    """Show post-filter messages using recorded boundaries, never fabricated redactions."""
    directory = Path(directory).resolve()
    sections = []
    locations = {log.parent.parent if log.parent.name == 'gateway' else log.parent for log in directory.rglob('requests.jsonl')}
    for location in sorted(locations):
        text = filtered_sections(location)
        sections.append(text)
        if location != directory:
            (location/'model-inputs.txt').write_text(TITLE + text, encoding='utf-8')
    path = directory/'model-inputs.txt'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(TITLE + ('\n\n'.join(sections) or 'No outgoing model requests were captured.\n'), encoding='utf-8')
    temporary.replace(path)
    return path


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='Saved LIVE run folder to summarize.')
    print(rebuild_model_inputs(parser.parse_args().directory))
