import hashlib
import http.client
import json
import os
import tempfile
from pathlib import Path
import re
import subprocess
import time

from .plan import require, text
from .transport import network_details, transient_poll_error


READY = ('completed', 'result_delivered')
FAILED = ('failed', 'error', 'cancelled', 'canceled', 'rejected', 'expired', 'compensated')
PENDING = ('pending', 'queued', 'processing', 'in_progress', 'running', 'created', 'scheduled')


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def receipt_ok(folder, files):
    return bool(files) and all(Path(name).name == name and (folder / name).is_file()
                               and (folder / name).resolve() == (folder / name)
                               and checksum(folder / name) == expected for name, expected in files.items())


def save_asset(folder, name, content, record):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    expected = hashlib.sha256(content).hexdigest()
    require(target.resolve() == target, 'Linked audio target')
    if not target.exists():
        # A unique temporary file avoids a stale .part preventing a safe download retry.
        with tempfile.NamedTemporaryFile('wb', dir=folder, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    require(checksum(target) == expected, 'Original checksum mismatch')
    record['files'][name] = expected
    record['bytes'] += len(content)


def order_id(response):
    value = response.get('id') or response.get('order_id')
    require(text(value) and re.fullmatch(r'[A-Za-z0-9_-]{1,96}', value), 'Missing Lumean order ID')
    return value


def create(client, payload, folder, record):
    status, result = client.api('/orders', payload)
    record['create_http'] = status
    record.update(order_id=order_id(result), status='ACCEPTED')


def poll(client, record, wait, retry_poll, save_poll):
    deadline = time.monotonic() + wait
    record.update(fetch_stage='poll', poll_count=0)
    for field in ('poll_retry', 'file_index', 'link_http'):
        record.pop(field, None)
    while True:
        for field in ('poll_http', 'poll_state', 'stitching'):
            record.pop(field, None)
        record['poll_count'] += 1
        try:
            status, result = client.api('/orders/' + record['order_id'])
        except (OSError, http.client.HTTPException) as error:
            if not retry_poll or not transient_poll_error(error) or time.monotonic() + 2 >= deadline:
                raise
            retry_poll = False
            record['poll_retry'] = {'poll_count': record['poll_count'], 'error': type(error).__name__,
                                    **network_details(error)}
            time.sleep(2)
            continue
        require(order_id(result) == record['order_id'], 'Lumean order ID mismatch')
        record['poll_http'] = status
        require(text(result.get('status')), 'Missing Lumean order status')
        state = result['status'].casefold()
        if result.get('files_expired') is True:
            state = 'expired'
        record['poll_state'] = state if state in READY + FAILED + PENDING else 'other'
        record['stitching'] = bool(result.get('stitching'))
        if save_poll is not None:
            save_poll(record)
        if state in FAILED:
            record['status'] = 'FAILED'
            return
        if state in READY and not record['stitching']:
            return result
        if time.monotonic() + 5 > deadline:
            record['status'] = 'ACCEPTED'
            return
        time.sleep(5)


def fetch(client, folder, record, wait, *, retry_poll=False, save_poll=None):
    result = poll(client, record, wait, retry_poll, save_poll)
    if result is None:
        return
    record['fetch_stage'] = 'files'
    for key in ('price_units', 'tokens_from_quota', 'tokens_from_payg'):
        if type(result.get(key)) is int:
            record[key] = result[key]
    paths = (result.get('result') or {}).get('files')
    require(isinstance(paths, list) and 1 <= len(paths) <= 20, 'Expected Lumean audio results')
    record['bytes'] = 0
    for index, path in enumerate(paths, 1):
        record.update(fetch_stage='files', file_index=index)
        record.pop('link_http', None)
        require(text(path), 'Missing Lumean audio path')
        suffix = Path(path).suffix.lower()
        require(suffix in ('.wav', '.mp3', '.mp4', '.m4a', '.flac', '.ogg') and '://' not in path,
                'Unsupported Lumean media path')
        name = f'audio-{index:02}{suffix}'
        if name in record['files'] and receipt_ok(folder, {name: record['files'][name]}):
            record['bytes'] += (folder / name).stat().st_size
            continue
        record['fetch_stage'] = 'link'
        status, link = client.api('/storage/url', {'path': path, 'download': True})
        record['link_http'] = status
        require(isinstance(link, dict) and text(link.get('url')), 'Missing Lumean audio URL')
        record['fetch_stage'] = 'download'
        content = client.download(link['url'])
        record['fetch_stage'] = 'probe'
        probe = subprocess.run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'pipe', '-select_streams',
                                'a:0', '-show_entries', 'stream=codec_type', '-of', 'json', '-i', 'pipe:0'],
                               input=content, capture_output=True, check=True, timeout=30)
        require(json.loads(probe.stdout).get('streams'), 'No audio stream')
        record['fetch_stage'] = 'save'
        save_asset(folder, name, content, record)
    record.update(status='COMPLETE', fetch_stage='complete')
