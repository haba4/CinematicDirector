from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import time

from . import delivery, plan
from .plan import digest, require, safe_path, unique
from .transport import ApiError, network_details


def read(path):
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)


@contextmanager
def exclusive(root):
    path = safe_path(root, root / 'audio/orders/.lumean.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise plan.Invalid('Another Lumean operation is running in this film') from None
        yield


def preflight(root, orders, originals, jobs):
    existing, seen = {}, {}
    if orders.is_dir():
        for folder in orders.iterdir():
            if not folder.is_dir():
                continue
            state = safe_path(root, folder / 'state.json')
            require(state.is_file(), 'Incomplete journal: reconcile before submitting')
            entry = read(state)
            require(entry.get('id') == folder.name, 'Journal ID mismatch')
            seen[entry['identity']] = folder.name
            existing[folder.name] = entry
    records = {}
    for label, (payload, identity) in jobs.items():
        folder = safe_path(root, originals / label)
        require(seen.get(identity, label) == label, f'{label}: reuse the existing audio ID')
        if label in existing:
            entry = existing[label]
            require(entry['identity'] == identity and entry['request_sha256'] == digest(payload),
                    f'{label}: immutable order ID; changed parameters require a new ID')
            if entry['status'] == 'COMPLETE':
                require(delivery.receipt_ok(folder, entry['files']), f'{label}: original missing/changed')
        else:
            require(not folder.exists(), f'{label}: untracked original')
            entry = {'id': label, 'identity': identity, 'request_sha256': digest(payload),
                     'type': payload['task_type'], 'status': 'NEW'}
        records[label] = entry
    return records, existing


def submit_one(client, payload, folder, state, entry, stop):
    if stop.is_set():
        return
    state.parent.mkdir(exist_ok=False)
    entry.update(status='UNKNOWN', started_utc=datetime.now(timezone.utc).isoformat(),
                 files={}, bytes=0, price_units=None)
    save(state, entry)  # Durable before POST; never automatically resend UNKNOWN.
    try:
        delivery.create(client, payload, folder, entry)
    except Exception as error:
        entry['error'] = type(error).__name__
        if isinstance(error, ApiError):
            entry['error_http'] = error.status
            if error.details:
                entry['error_details'] = error.details
            if not entry.get('create_http') and error.status in (400,401,403,404,422,429):
                entry['status'] = 'REJECTED'
        else:
            entry.update(network_details(error))
        stop.set()
    entry['updated_utc'] = datetime.now(timezone.utc).isoformat()
    save(state, entry)
    save(state.with_name('create-receipt.json'), entry)


def fetch_one(client, folder, state, entry, wait):
    for field in ('error','error_http','error_details','network_phase','proxy_http','errno','winerror'):
        entry.pop(field, None)
    try:
        delivery.fetch(client, folder, entry, wait, retry_poll=True,
                       save_poll=lambda record: save(state, record))
    except Exception as error:
        entry['status'] = 'FETCH_ERROR'
        entry['error'] = type(error).__name__
        if isinstance(error, ApiError):
            entry['error_http'] = error.status
            if error.details:
                entry['error_details'] = error.details
        else:
            entry.update(network_details(error))
    entry['updated_utc'] = datetime.now(timezone.utc).isoformat()
    save(state, entry)


def run(action, manifest, client=None, *, root=None, allow_paid=False, workers=3, wait=120):
    require(action in ('plan','status','submit','fetch','produce'), 'Invalid action')
    require(1 <= workers <= 3 and 0 <= wait <= 1800, 'Invalid workers or wait')
    root = Path.cwd().resolve() if root is None else Path(root)
    film, jobs = plan.parse(manifest, root=root)
    orders = safe_path(root, root / 'audio/orders/lumean')
    originals = safe_path(root, root / 'audio/originals/lumean')
    with exclusive(root):
        records, existing = preflight(root, orders, originals, jobs)
        new = [label for label, entry in records.items() if entry['status'] == 'NEW']
        if action in ('submit','produce') and new:
            require(allow_paid, 'Paid generation requires explicit --allow-paid from authorized mission')
            require(not any(entry['status'] == 'UNKNOWN' for entry in existing.values()),
                    'Unknown prior POST: reconcile before creating new orders; fetch existing orders separately')
            require(not any(entry['status'] in ('REJECTED','FAILED') for entry in records.values()),
                    'Rejected/failed order: inspect journal, use a separate corrected batch only if no duplicate charge')
            require(client.check().get('active') is True, 'Lumean API key not active')
            orders.mkdir(parents=True, exist_ok=True)
            stop = Event()
            def send(label):
                submit_one(client, jobs[label][0], originals / label,
                           orders / label / 'state.json', records[label], stop)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(send, new))
        if action in ('fetch','produce'):
            pending = [label for label, entry in records.items()
                       if entry['status'] in ('ACCEPTED','FETCH_ERROR')]
            def fetch(label):
                delivery.order_id({'id': records[label]['order_id']})
                fetch_one(client, originals / label, orders / label / 'state.json', records[label], wait)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(fetch, pending))
        return {'film': film, 'provider': 'lumean', 'count': len(jobs),
                'new': [label for label, entry in records.items() if entry['status'] == 'NEW'],
                'statuses': {label: entry['status'] for label, entry in records.items()},
                'orders': {label: {k: entry[k] for k in ('order_id','files','price_units',
                          'tokens_from_quota','tokens_from_payg','error','error_http') if k in entry}
                          for label, entry in records.items() if entry['status'] != 'NEW'}}
