import csv
import functools
import re
from pathlib import Path

import numpy as np
import onnxruntime as ort

from shared.core import RATE, VENDOR, atomic, check, checksum, digest, ff, read, save, seconds


@functools.lru_cache(maxsize=2)
def network(name):
    options = ort.SessionOptions()
    options.inter_op_num_threads = options.intra_op_num_threads = 1
    return ort.InferenceSession(str(VENDOR / name), options, providers=['CPUExecutionProvider'])


def subtitle_ranges(path):
    pattern = r'((?:\d+:)?\d{2}:\d{2}[.,]\d+)\s*-->\s*((?:\d+:)?\d{2}:\d{2}[.,]\d+)'
    matches = re.findall(pattern, path.read_text(encoding='utf-8-sig'))
    check(matches, 'Не найдены таймкоды SRT/VTT в UTF-8.')
    return [(seconds(left), seconds(right)) for left, right in matches]


def merge_ranges(ranges, duration):
    merged = []
    for left, right in sorted(ranges):
        left, right = max(0, left), min(duration, right)
        if left >= right:
            continue
        if merged and left - merged[-1][1] <= 0.28:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return merged


def vad(raw):
    session = network('silero_vad.onnx')
    state = np.zeros((2, 1, 128), np.float32)
    window = np.zeros((1, 576), np.float32)
    rate = np.array(16000, dtype=np.int64)
    intervals = []
    start = None
    for pos in range(0, len(raw), 512):
        block = raw[pos:pos + 512]
        window[0, 64:] = 0
        window[0, 64:64 + len(block)] = block
        probability, state = session.run(None, {'input': window, 'state': state, 'sr': rate})
        window[0, :64] = window[0, -64:]
        moment = pos / 16000
        if start is None and probability.item() >= 0.52:
            start = moment
        elif start is not None and probability.item() < 0.32:
            if moment - start >= 0.064:
                intervals.append([start - 0.08, moment + 0.13])
            start = None
    if start is not None:
        intervals.append([start - 0.08, len(raw) / 16000])
    return intervals


def analyze(root, project, notify=print):
    movie, mix = project['movie'], project['mix']
    mode = mix['speech']
    check(mode in ('vad', 'subtitles', 'off'), 'speech: vad, subtitles или off')
    subs = root / mix['subtitles'] if mode == 'subtitles' else None
    key = digest([movie['identity'], movie['track'], mode, checksum(subs) if subs else None, 2])
    result_path = root / 'analysis.json'
    if result_path.exists() and (result := read(result_path)).get('key') == key:
        return result
    notify('Анализ исходной дорожки и пауз…')
    guide = root / 'cache' / f"guide-{movie['track']}.f32"
    if not guide.exists():
        with atomic(guide) as temp:
            ff('-copyts', '-i', movie['source'], '-map', f"0:a:{movie['track']}", '-af',
               f"asetpts=PTS-({movie['start']})/TB,aresample=16000:async=1:first_pts=0", '-ac', '1', '-f', 'f32le', temp)
    check(guide.stat().st_size > 0, 'Пустая звуковая дорожка.')
    raw = np.memmap(guide, dtype='<f4', mode='r')
    levels = []
    for position in range(0, len(raw), 16000 * 60):
        part = raw[position:position + 16000 * 60]
        chunks = np.pad(part, (0, -len(part) % 4000)).reshape(-1, 4000)
        levels.extend((10 * np.log10(np.mean(chunks * chunks, axis=1) + 1e-10)).tolist())
    intervals = []
    if mode == 'vad':
        notify('Silero VAD · поиск речи на этом компьютере…')
        intervals = vad(raw)
    elif subs:
        intervals = subtitle_ranges(subs)
    result = {'key': key, 'mode': mode, 'speech': merge_ranges(intervals, movie['duration']),
              'level_step': 0.25, 'levels_db': [round(level, 1) for level in levels]}
    save(result_path, result)
    return result


def vocal_scan(pcm):
    session = network('yamnet.onnx')
    with (VENDOR / 'yamnet_class_map.csv').open(encoding='utf-8') as table:
        labels = [row['display_name'] for row in csv.DictReader(table)]
    hits = []
    for offset in range(0, len(pcm), 16000 * 24):
        window = pcm[offset:offset + 16000 * 25]
        scores = session.run(['output_0'], {'waveform': np.ascontiguousarray(window)})[0][:, :36]
        for index, row in enumerate(scores):
            top = int(row.argmax())
            if row[top] >= (0.07 if 24 <= top <= 32 else 0.16):
                hits.append({'at': round(offset / 16000 + index * 0.48, 3), 'category': labels[top],
                             'score': round(float(row[top]), 4)})
    for left, right in merge_ranges(vad(pcm), len(pcm) / 16000):
        if right - left >= 0.42:
            hits.append({'at': round(left, 3), 'until': round(right, 3), 'category': 'Silero: возможная речь'})
    return sorted(hits, key=lambda hit: hit['at'])


def meter(args):
    text = ff(*args, '-af', 'ebur128=peak=true:framelog=quiet', '-f', 'null', '-', log=True)
    def metric(label):
        value = re.findall(label + r':\s*([\d.+-]+|-inf)\s', text.split('Summary:')[-1])
        check(value, f'FFmpeg: не удалось получить {label}')
        return float(value[-1]) if value[-1] != '-inf' else -120
    return {'lufs': metric('I'), 'peak_dbtp': metric('Peak'), 'lra': metric('LRA')}


def raw_args(path):
    return ['-f', 'f32le', '-ar', RATE, '-ac', 2, '-i', path]


def asset(root, path, notify=print):
    path = Path(path).resolve()
    source_hash = checksum(path)
    base = root / 'cache' / 'assets' / source_hash
    raw = base.with_suffix('.f32')
    record = base.with_suffix('.json')
    if raw.exists() and record.exists():
        info = read(record)
        if info.get('version') == 2 and checksum(raw) == info.get('pcm_sha256'):
            return {**info, 'pcm': str(raw), 'source': str(path)}
    notify(f'Проверка вокала и уровня · {path.name}')
    with atomic(raw) as temp:
        ff('-xerror', '-i', path, '-map', '0:a:0', '-ar', RATE, '-ac', 2, '-f', 'f32le', temp)
    check(checksum(path) == source_hash, f'Файл менялся во время проверки: {path}')
    count = raw.stat().st_size // 8
    check(count > 0, f'Пустой материал: {path.name}')
    levels = meter(raw_args(raw))
    check(levels['lufs'] > -69, f'Пустая или неслышимая запись: {path.name}')
    mono = base.with_suffix('.mono')
    with atomic(mono) as temp:
        ff(*raw_args(raw), '-ac', 1, '-ar', 16000, '-f', 'f32le', temp)
    signal = np.memmap(mono, dtype='<f4', mode='r')
    hits = vocal_scan(signal)
    del signal
    mono.unlink(missing_ok=True)
    info = {'version': 2, 'sha256': source_hash, 'samples': count, 'pcm_sha256': checksum(raw),
            'duration': count / RATE, **levels, 'alerts': hits}
    save(record, info)
    return {**info, 'pcm': str(raw), 'source': str(path)}


def reviews(root):
    return read(root / 'reviews.json') if (root / 'reviews.json').exists() else {}


def verdict(root, info, decision, checked_alerts=False):
    from datetime import datetime, timezone
    check(decision in ('instrumental', 'reject'), 'Неизвестное решение')
    check(not info['alerts'] or decision == 'reject' or checked_alerts,
          'Есть сигналы вокала. Прослушайте отмеченные места и подтвердите ложное срабатывание отдельно.')
    entries = reviews(root)
    entries[info['sha256']] = {'decision': decision, 'reviewed_alerts': checked_alerts,
                               'utc': datetime.now(timezone.utc).isoformat(), 'source': info['source']}
    save(root / 'reviews.json', entries)
