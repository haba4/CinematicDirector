import math
from pathlib import Path

import numpy as np

from shared.core import RATE, atomic, check, clock, digest, samples, save
from music.direction import project_plan, source_path
from shared.listening import asset, reviews

BLOCK = 60 * RATE


def inspect_sources(root, project, notify=print):
    scenes, _ = project_plan(project, skip_drafts=True)
    results = {}
    missing = []
    for scene in scenes:
        for part in scene['parts']:
            try:
                path = source_path(root, project, part)
            except (ValueError, FileNotFoundError) as error:
                missing.append(str(error))
                continue
            if path not in results:
                results[path] = asset(root, path, notify)
    report = {'assets': list(results.values()), 'missing': list(dict.fromkeys(missing))}
    save(root / 'plans/inspection.json', report)
    return report


def signal(info):
    return np.memmap(info['pcm'], dtype='<f4', mode='r', shape=(info['samples'], 2))


def features(data):
    mono = np.mean(data, axis=1)
    size = min(16384, len(mono))
    mono = mono[:size]
    scale = math.sqrt(float(np.mean(mono ** 2)))
    power = np.abs(np.fft.rfft(mono * np.hanning(size))) ** 0.7
    frequencies = np.fft.rfftfreq(size, 1 / RATE)
    valid = (frequencies >= 55) & (frequencies <= 3000)
    bins = np.rint(69 + 12 * np.log2(frequencies[valid] / 440)).astype(int) % 12
    profile = np.bincount(bins, weights=power[valid], minlength=12)
    return profile / (np.linalg.norm(profile) + 1e-10), 20 * math.log10(scale + 1e-8)


def choose(part, info, previous, last, gain):
    margin = info['samples'] - part['size']
    check(margin >= 0, f"{Path(info['source']).name}: нужно {part['size']/RATE:.3f} с, доступно {info['duration']:.3f} с. Сократите окно или добавьте фразу.")
    if 'in' in part:
        check(part['in'] <= margin, 'Фрагмент выходит за пределы исходника. Проверьте точку входа.')
        return part['in'], None
    if not previous or margin == 0:
        return 0, None
    fade = part['overlap']
    center = fade // 2
    look = min(16384, part['size'] - center, previous['size'] - center)
    if look < 256:
        return 0, None
    outgoing = signal(previous['media'])
    finish = previous['in'] + previous['size'] - center
    old_profile, old_level = features(outgoing[finish-look:finish])
    incoming = signal(info)
    options = []
    stop = min(margin, RATE * 4)
    positions = set(range(0, stop + 1, RATE // 10)) | {stop}
    if last and margin < RATE * 6:
        positions.add(margin)
    for pos in positions:
        block = incoming[pos+center:pos+center+look]
        profile, level = features(block)
        distance = 1 - float(profile @ old_profile)
        delta = abs(old_level + previous['gain'] - level - gain)
        attack = abs(float(np.mean(np.abs(block[:look//4])) - np.mean(np.abs(block[-look//4:]))))
        cost = distance + min(delta, 25) * 0.022 + min(attack, 0.2) + 0.04 * pos / RATE
        if last and pos == margin:
            cost -= 0.15
        options.append((cost, pos, round(distance, 3), round(delta, 2)))
    cost, pos, distance, delta = min(options)
    return pos, {'estimated_cost': round(cost, 3), 'chroma_distance': distance, 'local_delta_db': delta,
                 'audition': distance > 0.38 or delta > 8}


def resolve(root, project, left, right, final, notify=print):
    scenes, _ = project_plan(project, skip_drafts=not final)
    check(scenes, 'Музыкальная карта пуста. Добавьте хотя бы одну сцену.')
    accepted = reviews(root)
    catalog, events, pending = {}, [], set()
    for scene in scenes:
        if scene['end'] <= left or scene['start'] >= right:
            continue
        item = scene['cue']
        previous = None
        for index, part in enumerate(scene['parts']):
            if part['start'] >= right:
                break
            path = source_path(root, project, part)
            if path not in catalog:
                catalog[path] = asset(root, path, notify)
            info = catalog[path]
            review = accepted.get(info['sha256'], {})
            check(review.get('decision') != 'reject', f'{path.name}: запись отклонена. Замените её.')
            if review.get('decision') != 'instrumental' or (info['alerts'] and not review.get('reviewed_alerts')):
                pending.add(str(path))
            is_fx = item.get('kind') == 'sfx'
            correction = min(12.0, -10 - info['peak_dbtp']) if is_fx else min(15.0, float(project['mix']['music_lufs']) - info['lufs'])
            gain = correction + float(item['gain_db']) + part['gain_db']
            offset, join = choose(part, info, previous, index == len(scene['parts']) - 1, gain)
            event = {'start': part['start'], 'size': part['size'], 'in': offset, 'gain': round(gain, 3),
                     'kind': item.get('kind', 'music'), 'pan': float(item.get('pan', 0)),
                     'media': info, 'join': join, 'scene': item['title'], 'scene_start': scene['start'],
                     'scene_end': scene['end'], 'fade_in': samples(item['fade_in']), 'fade_out': samples(item['fade_out']),
                     'cross_in': part['overlap'], 'curve': item['curve'], 'envelope': item['envelope'],
                     'cross_out': samples(item['overlap']) if index+1 < len(scene['parts']) else 0}
            if event['start'] + event['size'] > left:
                events.append(event)
            previous = event
    if final and pending:
        raise ValueError(f'Не подтверждено отсутствие вокала: {len(pending)} записей. Откройте «Приёмка».\n' + '\n'.join(sorted(pending)[:3]))
    check(events or not final, 'Нет музыки в выбранном диапазоне.')
    return events, sorted(pending)


def automation(item, positions):
    curve = np.ones(len(positions), dtype=np.float32)
    relative = positions - item['scene_start']
    if item['envelope']:
        moments, gains = zip(*item['envelope'])
        curve *= np.power(10.0, np.interp(relative, [samples(moment) for moment in moments], gains) / 20)
    for distance, length in ((relative, item['fade_in']), (item['scene_end']-1-positions, item['fade_out']),
                             (positions-item['start'], item['cross_in']), (item['start']+item['size']-1-positions, item['cross_out'])):
        if length:
            ramp = np.clip(distance / length, 0, 1)
            curve *= np.sin(np.pi / 2 * ramp) if item['curve'] == 'qsin' else ramp
    return curve * (10 ** (item['gain'] / 20))


def duck(data, origin, speech, mix):
    attack, release = samples(mix['attack']), samples(mix['release'])
    control = np.zeros(len(data), np.float32)
    for start, end in speech:
        enter, leave = samples(start) - origin, samples(end) - origin
        left, right = max(0, enter-attack), min(len(data), leave+release)
        if right <= left:
            continue
        indices = np.arange(left, right)
        ramp = np.minimum(1, np.minimum((indices-enter+attack) / attack, (leave+release-indices) / release))
        control[left:right] = np.maximum(control[left:right], ramp)
    data *= np.power(10.0, -float(mix['duck_db']) * control[:, None] / 20)


def edit_list(events):
    return [{**{name: value for name, value in event.items() if name != 'media'},
             'source': event['media']['source'], 'sha256': event['media']['sha256'],
             'time': clock(event['start'] / RATE)} for event in events]


def blocks(root, events, speech, mix, left, right, notify=print, kind='music'):
    cache = root / 'cache/blocks'
    for start in range(left, right, BLOCK):
        stop = min(start + BLOCK, right)
        active = [event for event in events if event['start'] < stop and event['start'] + event['size'] > start]
        talking = [span for span in speech if span[0] < stop / RATE + float(mix['attack']) and span[1] > start / RATE - float(mix['release'])]
        key = digest([4, kind, start, stop, edit_list(active), talking, mix])
        path = cache / f'{key}.f32'
        if not path.exists() or path.stat().st_size != (stop-start)*8:
            notify(f'{kind.upper()} · {clock(start/RATE)} / {clock(right/RATE)}')
            data = np.zeros((stop-start, 2), dtype='<f4')
            for event in active:
                source = signal(event['media'])
                first = max(start, event['start'])
                last = min(stop, event['start'] + event['size'])
                for pos in range(first, last, RATE * 4):
                    size = min(last-pos, RATE * 4)
                    offset = pos - event['start'] + event['in']
                    gain = automation(event, np.arange(pos, pos+size))
                    segment = source[offset:offset+size] * gain[:, None]
                    pan = event['pan']
                    if pan:
                        segment[:, 0 if pan > 0 else 1] *= math.sqrt(1-abs(pan))
                    data[pos-start:pos-start+size] += segment
            if talking:
                duck(data, start, talking, mix)
            check(np.isfinite(data).all(), 'Некорректные отсчёты в музыке.')
            with atomic(path) as temp:
                data.tofile(temp)
        yield path
