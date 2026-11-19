"""Readable views of captured request bodies; raw captures remain authoritative."""
import json
from pathlib import Path

TITLE = 'MODEL INPUTS — client outgoing request attempts\nReceipt by the model is not established by this file.\nComplete request bodies are shown; authentication headers are excluded.\n\n'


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
        path = target / 'model-inputs.txt'
        first = not path.exists()
        relative = directory.relative_to(target) if directory != target else Path('.')
        with path.open('a', encoding='utf-8') as stream:
            if first:
                stream.write(TITLE)
            stream.write(section(directory, record, relative))


def rebuild_model_inputs(directory):
    """Backfill a LIVE folder from existing captures, making no model calls."""
    directory = Path(directory).resolve()
    sections = []
    for log in sorted(directory.rglob('requests.jsonl')):
        local = []
        for line in log.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            local.append(section(log.parent, record, Path('.')))
            sections.append(section(log.parent, record, log.parent.relative_to(directory)))
        if log.parent != directory:
            (log.parent / 'model-inputs.txt').write_text(TITLE + ''.join(local), encoding='utf-8')
    path = directory / 'model-inputs.txt'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(TITLE + (''.join(sections) or 'No outgoing model requests were captured.\n'), encoding='utf-8')
    temporary.replace(path)
    return path


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='Saved LIVE run folder to summarize.')
    print(rebuild_model_inputs(parser.parse_args().directory))
