import argparse
import json
import re
from fractions import Fraction
from pathlib import Path

import numpy as np

from shared.core import RATE, check, digest, read, save, stamp
from montage.rushes import at, initialize, inspect, signature

SHAPES = ('cut', 'action', 'match', 'reaction', 'occlusion', 'ellipsis', 'dip', 'cover')
MUSIC = ('none', 'bridge', 'J', 'L', 'break')


def settings(root):
    reel = read(root / 'reel.json')
    check(reel['version'] == 1 and len(reel['clips']) >= 2, 'Проверьте формат reel.json.')
    check(1 <= Fraction(reel['fps']) <= 120 and all(isinstance(reel[key], int) and 16 <= reel[key] <= 8192
          and not reel[key] % 2 for key in ('width', 'height')), 'Проверьте fps и чётные размеры кадра.')
    return reel


def folder(root, info):
    return root / 'rushes' / info['key'][:16]


def limits(clip, info):
    picture = clip['protect_picture']
    sound = clip['protect_audio'] + info['speech'] + info['attacks']
    length = info['duration']
    for ranges, end in [(picture, length), (clip['protect_audio'], info['audio_samples']/RATE)]:
        for left, right in ranges:
            check(0 <= left < right <= end + 0.001, f"{clip['file']}: неправильные защищённые границы {left}…{right}")
    return {'first_picture': min([length] + [left for left, _ in picture]),
            'last_picture': max([0] + [right for _, right in picture]),
            'first_sound': round(RATE * min([length] + [left for left, _ in sound])),
            'last_sound': round(RATE * max([0] + [right for _, right in sound]))}


def direction(images, index, step):
    previous, current = images[index-step], images[index]
    reference = previous[3:-3, 4:-4].astype(np.float32)
    def error(horizontal, vertical):
        return float(np.mean(np.abs(reference - current[3+vertical:len(current)-3+vertical,
                                                        4+horizontal:current.shape[1]-4+horizontal])))
    baseline = error(0, 0)
    best, across, down = min((error(across, down), across, down) for across in range(-3, 4) for down in range(-2, 3))
    return [across, down] if baseline > 2 and best < baseline * 0.86 else [0, 0]


def edge(root, info, outgoing, fps):
    images = np.load(folder(root, info) / 'edges.npy')[int(outgoing)]
    embeddings = np.load(folder(root, info) / 'vectors.npy')
    frames = np.array([item['frame'] for item in info['vision']])
    scores = [item['anchor_logits'] for item in info['vision']]
    anchor = np.array([row[-1 if outgoing else 0] for row in scores]) if info['anchors_en'] else None
    options = []
    step = min(max(1, round(fps/12)), len(images)//2)
    maximum = min(round(fps*.85), info['frames']//4, len(images)-step-1)
    for drop in range(0, maximum+1, max(1, round(fps/30))):
        frame = info['frames']-1-drop if outgoing else drop
        local = len(images)-1-drop if outgoing else drop
        nearest = int(np.abs(frames-frame).argmin())
        margin = max(0, float(anchor.max()-anchor[nearest])) if anchor is not None else 0
        options.append({'drop': drop, 'rgb': images[local].astype(np.float32), 'vector': embeddings[nearest],
                        'flow': direction(images, local if outgoing else local+step, step),
                        'anchor_gap': round(margin, 2), 'luma': info['luma'][frame],
                        'shot': info['vision'][nearest]['framing_hint']})
    return options


def distances(left, right):
    return {'cosine': round(float(left['vector'] @ right['vector']), 4),
            'pixel_delta': round(float(np.abs(left['rgb'] - right['rgb']).mean()), 2),
            'brightness_delta': round(abs(left['luma']-right['luma']), 1),
            'anchor_gap': [left['anchor_gap'], right['anchor_gap']],
            'flow': [left['flow'], right['flow']], 'framing_hint': [left['shot'], right['shot']]}


def continuity_hint(before, after, left, right, facts):
    def terms(clip):
        return set(re.findall(r'[^\W\d_]{5,}', (clip['beat']+' '+clip['prompt']).casefold()))
    shared = sorted(terms(before) & terms(after))[:12]
    old = {event[1] for event in left['events'] if left['duration']-event[0] < 3}
    new = {event[1] for event in right['events'] if event[0] < 3}
    background = sorted((old & new)-{'Music', 'Silence', 'Speech', 'Conversation', 'Narration, monologue'})
    relation = after['relation']
    reason = 'Связь указана в монтажном задании.'
    if relation == 'unknown':
        if before['location'] and after['location']:
            relation = 'continuous' if before['location'] == after['location'] else 'new_place'
            reason = 'Сопоставлены заданные места действия.'
        elif facts['cosine'] > .87 and (shared or background or facts['pixel_delta'] < 20):
            relation = 'continuous'
            reason = 'Сходны изображения и есть общие признаки. Уточнить фазу действия.'
        else:
            reason = 'Недостаточно признаков для вывода о сюжете. Сохранить порядок, сравнить промпты и результат.'
    return relation, {'basis': reason, 'shared_terms': shared, 'shared_sound_labels': background}


def split(shift_ms, fade_ms):
    check(abs(shift_ms) <= 5000 and 0 <= fade_ms <= 2000, 'Проверьте сдвиг (±5000 мс) и кроссфейд (0…2000 мс).')
    center, width = round(shift_ms*48), round(fade_ms*48)
    return center-width//2, center-width//2+width


def level(info, sample):
    levels = info['rms_10ms']
    return levels[min(len(levels)-1, max(0, sample//480))]


def recommend(root, reel, index, left, right):
    fps = float(Fraction(reel['fps']))
    before, after = reel['clips'][index:index+2]
    outgoing, incoming = edge(root, left, True, fps), edge(root, right, False, fps)
    tail, head = limits(before, left), limits(after, right)
    initial = distances(outgoing[0], incoming[0])
    relation, basis = continuity_hint(before, after, left, right, initial)
    check(relation in ('unknown', 'continuous', 'reaction', 'new_place', 'ellipsis'), 'Неизвестная связь сцен: ' + relation)
    continuity = relation == 'continuous'
    clocks = [(0, 0), (0, 40), (0, 100)]
    if relation != 'ellipsis':
        clocks += [(shift, 80) for shift in (-200, -400, -600, 200, 400, 600)]
    ranked = {}
    for exit_edge in outgoing:
        out_frame = left['frames']-exit_edge['drop']
        if out_frame/fps < tail['last_picture'] - 0.0001:
            continue
        end = at(out_frame, reel['fps'])
        for entry in incoming:
            begin = at(entry['drop'], reel['fps'])
            if begin / RATE > head['first_picture'] + 0.0001:
                continue
            data = distances(exit_edge, entry)
            motion = int(np.dot(*data['flow']))
            visual = (1-data['cosine'])*13 + data['pixel_delta']/22 + data['brightness_delta']/25 if continuity else 0
            visual += min(2.5, sum(data['anchor_gap'])*.22)
            if continuity and motion:
                visual += -1.2 if motion > 0 else 2
            if min(exit_edge['luma'], entry['luma']) < 7 and relation != 'ellipsis':
                visual += 1.5
            loss = (exit_edge['drop'] + entry['drop'])/fps
            for shift, fade in clocks:
                low, high = split(shift, fade)
                if end+high > left['audio_samples']+1 and (high or fade):
                    continue
                if begin+low < 0 or end+low < tail['last_sound']-1 or begin+high > head['first_sound']+1:
                    continue
                if end+low < RATE*.02 or begin+high >= right['audio_samples']:
                    continue
                first, second = level(left, end+low-1), level(right, begin+high)
                noise = (max(-60, first)+max(-60, second)+120)/60 + min(15, abs(first-second))/18
                preference = 0.55 if shift else 0
                if (relation == 'reaction' and shift > 0) or (relation == 'new_place' and shift < 0):
                    preference = -1.7
                if not fade and max(first, second) > -52:
                    preference += 0.9
                score = loss*2.6 + visual + noise + preference
                kind = 'J' if shift < 0 else 'L' if shift > 0 else 'sync'
                if kind not in ranked or score < ranked[kind][0]:
                    ranked[kind] = (score, {'a_drop': exit_edge['drop'], 'b_drop': entry['drop'],
                                            'sound_ms': shift, 'fade_ms': fade, 'evidence': data})
    candidates = [value for _, value in sorted(ranked.values(), key=lambda item: item[0])]
    choice = candidates[0] if candidates else {'a_drop': 0, 'b_drop': 0, 'sound_ms': 0, 'fade_ms': 0,
                                               'evidence': distances(outgoing[0], incoming[0])}
    facts = choice['evidence']
    risks = []
    if after['relation'] == 'unknown':
        risks.append('Уточнить смысловую связь: действие, ответ, перенос или пропуск времени.')
    if max(facts['anchor_gap']) > 4:
        risks.append('Заявленный начальный или конечный образ лучше совпадает с другим моментом. Найти его по кадрам.')
    if initial['pixel_delta'] < 2:
        risks.append('Почти одинаковые кадры на границе. Исключить повтор и двойную остановку.')
    if relation == 'reaction':
        risks.append('Проверить взгляд и длительность реакции. Лицо не обязано совпадать с предыдущим планом.')
    if continuity and (facts['cosine'] < .77 or np.dot(*facts['flow']) < 0 or facts['brightness_delta'] > 45):
        risks.append('Возможный скачок действия/оси/света. Проверить фазу, найти реакцию или перебивку.')
    if not candidates or (choice['fade_ms'] == 0 and (tail['last_sound'] >= left['audio_samples']-480 or head['first_sound'] <= 480)):
        risks.append('Речь или атака у края: проверить полноту слова и хвост. При необходимости запросить запас.')
    if any(event[1] == 'Music' for info in (left, right) for event in info['events']):
        risks.append('YAMNet: возможна уже встроенная музыка. Проверить до назначения партитуры.')
    if choice['sound_ms']:
        risks.append('Проверить, что за кадром нет видимого удара или говорящих губ в другом плане.')
    shape = {'reaction': 'reaction', 'ellipsis': 'ellipsis'}.get(relation, 'cut')
    if relation == 'continuous' and np.dot(*facts['flow']) > 0:
        shape = 'action'
    decision = {key: value for key, value in choice.items() if key != 'evidence'}
    music = 'bridge' if continuity and (facts['cosine'] < .77 or facts['brightness_delta'] > 45) else 'none'
    decision.update({'shape': shape, 'curve': 'qsin', 'cover': None, 'dip_frames': 0, 'music': music,
                     'music_before_s': None, 'music_after_s': None, 'reveal_b': None, 'sfx': [], 'note': ''})
    return decision, {'relation': relation, **basis, 'candidates': candidates, 'untrimmed': initial,
                      'risks': risks, 'check': 'Выход A → вход B: причина, взгляд, фаза, результат, слышимое до/после, ритм.'}


def scan(root, notify=print):
    reel = settings(root)
    reports = []
    for index, clip in enumerate(reel['clips'], 1):
        notify(f"{index}/{len(reel['clips'])} · {Path(clip['file']).name} · изображение и звук")
        reports.append(inspect(root, reel, clip))
    target = root / 'cuts.json'
    old = read(target)['cuts'] if target.exists() else []
    cuts = []
    if old and [item['pair'] for item in old] != [[before['key'], after['key']] for before, after in zip(reports, reports[1:])]:
        save(root / 'history' / f'cuts-{digest(old)[:16]}.json', {'cuts': old})
    for index, (left, right) in enumerate(zip(reports, reports[1:])):
        pair = [left['key'], right['key']]
        if index < len(old) and old[index]['pair'] == pair:
            cuts.append(old[index])
            continue
        notify(f'Поиск стыка {index+1}/{len(reports)-1}')
        decision, analysis = recommend(root, reel, index, left, right)
        cuts.append({'number': index+1, 'pair': pair, 'decision': decision, 'analysis': analysis})
    save(target, {'cuts': cuts})
    save(root / 'index.json', [{'clip': index+1, 'file': info['file'], 'frames': info['frames'],
                               'report': str(folder(root, info)/'analysis.json'), 'beat': clip['beat'],
                               'location': clip['location']} for index, (info, clip) in enumerate(zip(reports, reel['clips']))])
    return cuts


def project(root):
    reel = settings(root)
    cuts = read(root / 'cuts.json')['cuts']
    keys = [signature(reel, clip) for clip in reel['clips']]
    check(len(cuts) == len(keys)-1 and all(cut['pair'] == keys[index:index+2] and cut['number'] == index+1
          for index, cut in enumerate(cuts)), 'Изменились исходники или порядок. Снова выполните scan.')
    reports = [read(root / 'rushes' / key[:16] / 'analysis.json') for key in keys]
    check([item['key'] for item in reports] == keys, 'Неверная версия анализа.')
    return reel, reports, cuts


def edit_key(cut):
    decision = cut['decision']
    cover = decision['cover']
    return digest([cut['pair'], {key: value for key, value in decision.items() if key != 'note'},
                   stamp(Path(cover['file'])) if cover else None])


def approved(cut):
    return bool(cut.get('approved')) and cut['approved'] == edit_key(cut) and bool(cut['decision']['note'].strip())


def choose(root, number, updates):
    from montage.conform import transition
    _, _, cuts = project(root)
    check(1 <= number <= len(cuts), 'Нет такого стыка.')
    cut = cuts[number-1]
    check(isinstance(updates, dict) and updates.keys() <= cut['decision'].keys(), 'Неизвестное поле решения.')
    cut['decision'].update(updates)
    transition(cut['decision'])
    cut.pop('approved', None)
    save(root / 'cuts.json', {'cuts': cuts})
    return cuts


def approve(root, number, note):
    _, _, cuts = project(root)
    check(1 <= number <= len(cuts) and note.strip(), 'Укажите номер стыка и мотивировку.')
    cut = cuts[number-1]
    key = edit_key(cut)
    receipt = root / 'reviews' / f'{number:04}' / 'preview.json'
    check(receipt.exists() and (receipt.parent/'Review.mkv').is_file() and read(receipt)['key'] == key,
          'Сначала сделайте и проверьте актуальное превью стыка.')
    cut['decision']['note'] = note.strip()
    cut['approved'] = key
    save(root / 'cuts.json', {'cuts': cuts})
    return cuts


def main(argv):
    from montage.conform import render
    parser = argparse.ArgumentParser(prog='director.py montage', description='Astra · монтаж сцен до музыкальной режиссуры')
    commands = parser.add_subparsers(dest='action', required=True)
    actions = {'init': 'создать reel.json в пустой папке из каталога роликов',
               'scan': 'проанализировать видео и звук, обновить карту стыков',
               'show': 'прочитать решение и анализ двух планов в JSON',
               'set': 'применить JSON правок и снять подтверждение стыка',
               'preview': 'собрать один стык со звуком для проверки',
               'previews': 'собрать недостающие и устаревшие превью стыков',
               'approve': 'подтвердить один просмотренный стык с мотивировкой',
               'rough': 'собрать черновой фильм целиком',
               'lock': 'создать новую версию Picture.mkv и Score после приёмки'}
    for name, description in actions.items():
        command = commands.add_parser(name, help=description, description=description)
        command.add_argument('root', type=Path)
        if name == 'init':
            command.add_argument('folder', type=Path)
        if name in ('show', 'set', 'preview', 'approve'):
            command.add_argument('number', type=int)
        if name == 'set':
            command.add_argument('changes', type=Path)
        if name == 'approve':
            command.add_argument('note')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.action == 'init':
        print(initialize(root, args.folder))
    elif args.action == 'scan':
        print('Стыков:', len(scan(root)))
    elif args.action == 'show':
        reel, reports, cuts = project(root)
        check(1 <= args.number <= len(cuts), 'Нет такого стыка.')
        index = args.number - 1
        cut = cuts[index]
        packet = {'cut': cut, 'approved': approved(cut), 'fps': reel['fps'], 'sides': []}
        for side in (index, index+1):
            info = reports[side]
            packet['sides'].append({**reel['clips'][side], 'folder': str(folder(root, info)),
                                    **{key: info[key] for key in ('duration', 'frames', 'speech', 'attacks', 'words', 'events')}})
        print(json.dumps(packet, ensure_ascii=False, indent=2))
    elif args.action == 'set':
        choose(root, args.number, read(args.changes))
    elif args.action == 'approve':
        approve(root, args.number, args.note)
    elif args.action == 'previews':
        _, _, cuts = project(root)
        for cut in cuts:
            number = cut['number']
            receipt = root / 'reviews' / f'{number:04}' / 'preview.json'
            if not (receipt.exists() and (receipt.parent / 'Review.mkv').exists() and read(receipt)['key'] == edit_key(cut)):
                print(render(root, 'preview', number))
    else:
        print(render(root, args.action, getattr(args, 'number', None)))
