import hashlib
import json
import math
from pathlib import Path
import re
from .transport import LUMEAN

LIMIT = 20  # Existing provider batch contract; subsequent batches allowed.
MUSIC_PROMPT_LIMIT = 450
MUSIC_MIN_MS = 10_000
MUSIC_MAX_MS = 30_000


class Invalid(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Invalid(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    allow_nan=False).encode()).hexdigest()


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), 'Duplicate JSON key')
    return result


def text(value):
    return isinstance(value, str) and bool(value.strip())


def safe_path(root, path):
    root, path = Path(root), Path(path)
    require(root.is_absolute() and root.resolve() == root, 'Film root must be canonical')
    path = path if path.is_absolute() else root / path
    require(path.is_relative_to(root) and path.resolve() == path,
            'Path outside film or linked path')
    return path


def parse(path, *, root, for_creation=True):
    path = safe_path(root, path)
    require(path.is_relative_to(root / 'audio'), 'Manifest must be inside film/audio')
    doc = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique)
    require(isinstance(doc, dict) and doc.keys() == {'film', 'provider', 'items'}, 'Invalid manifest')
    film, items = doc['film'], doc['items']
    require(film == root.name and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', film)
            and not Path(film).is_reserved(), 'Manifest film must match current folder name')
    require(doc['provider'] == LUMEAN, 'Provider must be lumean')
    require(isinstance(items, list) and 1 <= len(items) <= LIMIT, 'Expected 1–20 items per batch')
    jobs, identities = {}, set()
    for item in items:
        require(isinstance(item, dict) and item.keys() == {'id', 'payload'}, 'Invalid item')
        label, body = item['id'], item['payload']
        require(text(label) and re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', label)
                and not Path(label).is_reserved() and label not in jobs, 'Invalid or duplicate ID')
        require(isinstance(body, dict) and body.keys() == {'name','task_type','task_data'}
                and text(body['name']) and isinstance(body['task_data'], dict), 'Invalid payload')
        kind, data = body['task_type'], body['task_data']
        require(kind in ('music','sfx'), 'Only music and SFX are supported')
        require(type(data.get('n_variants', 1)) is int and data.get('n_variants', 1) == 1,
                'Request one variant')
        if kind == 'music':
            duration = data.get('music_length_ms')
            require(text(data.get('prompt')), 'Missing music prompt')
            require(data.get('force_instrumental') is True, 'Music must be instrumental')
            require(type(duration) is int and MUSIC_MIN_MS <= duration <= MUSIC_MAX_MS,
                    'Music duration must be 10000–30000 ms')
            require(len(data['prompt']) <= MUSIC_PROMPT_LIMIT, 'Music prompt exceeds 450 characters')
        else:
            duration = data.get('duration_seconds')
            require(text(data.get('text')) and type(duration) in (int,float)
                    and math.isfinite(duration) and 0 < duration <= 30, 'Invalid SFX text or duration')
        identity = digest([LUMEAN, {k:v for k,v in body.items() if k != 'name'}])
        require(identity not in identities, 'Duplicate audio request: reuse existing source')
        identities.add(identity)
        jobs[label] = (body, identity)
    return film, jobs
