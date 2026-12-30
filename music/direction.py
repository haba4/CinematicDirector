import copy
import json
import math
import re
import sys
from pathlib import Path

from shared.core import HOME, RATE, bounded, check, checksum, digest, read, run, samples, save

ADAPTER = HOME / 'music/Lumean/run.py'
RULE = ('Instrumental only. No voices, speech, words, lyrics, singing, humming, choir, chants, '
        'whispers, vocal samples or voice-like synths.')
VOCAL = re.compile(r'\b(?:vocals?|vocalis\w*|vocaliz\w*|voices?|sing(?:ing|er|ers)?|sung|lyrics?|spoken|speech|'
                   r'humming|hum|choirs?|choral|chant\w*|whisper\w*|rap(?:ping)?|a cappella|narrat\w*|dialog\w*|'
                   r'голос\w*|вокал\w*|хор(?:а|ом|ы|ов\w*|овой|овое)?|пени[ея]|петь|напе\w*|ш[её]пот\w*|реч[ьи]|слов[ао]|диктор\w*)\b', re.I)
SHAPES = ['sparse held tones', 'layered counterlines', 'a quieter register shift', 'broader sustained chords',
          'a measured pulse', 'a delicate answer', 'a darker variation', 'a gradual lift']


def cue(title, start, end):
    return {'title': title, 'kind': 'music', 'start': start, 'end': end, 'brief': 'Subtle tension, a slowly evolving texture.',
            'gain_db': 0, 'fade_in': 0.6, 'fade_out': 1.4, 'overlap': 1.5, 'curve': 'qsin',
            'sources': [], 'envelope': []}


def effect(title, start, end):
    return {**cue(title, start, end), 'kind': 'sfx', 'brief': '', 'overlap': 0, 'pan': 0,
            'gain_db': -3, 'fade_in': 0.005, 'fade_out': 0.08, 'curve': 'tri'}


def validate(project):
    mix = project['mix']
    for name, low, high in [('music_lufs', -48, -14), ('duck_db', 0, 30), ('attack', 0.01, 4),
                            ('release', 0.01, 10), ('ceiling', -12, -0.5)]:
        bounded(mix[name], low, high, name)
    for index, item in enumerate(project['cues'], 1):
        label = f"№{index} {item['title']}"
        check(item.get('kind', 'music') in ('music', 'sfx'), f'{label}: неизвестная дорожка.')
        bounded(item.get('pan', 0), -1, 1, 'Панорама')
        left, right = samples(item['start']), samples(item['end'])
        check(0 <= left < min(right, project['movie']['samples']) and right <= project['movie']['samples'] + 24, f'{label}: проверьте границы сцены.')
        check(samples(item['fade_in']) + samples(item['fade_out']) <= right - left, f'{label}: слишком длинные фейды.')
        bounded(item['gain_db'], -60, 15, label)
        bounded(item['overlap'], 0, 5, label)
        check(item['curve'] in ('qsin', 'tri'), f'{label}: curve = tri или qsin')
        previous = -1
        for moment, gain in item['envelope']:
            check(previous < samples(moment) <= right - left, f'{label}: точки автоматизации должны идти по возрастанию внутри сцены.')
            bounded(gain, -90, 15, label)
            previous = samples(moment)
        check(isinstance(item['sources'], list), f'{label}: источники задаются списком.')


def prompt(palette, brief, number, count):
    text = ' '.join(f'{palette} {brief}'.split())
    check(text, 'Укажите музыкальное задание.')
    conflict = VOCAL.search(text)
    check(not conflict, f'Уберите упоминание голоса: {conflict[0] if conflict else ""}. Запрет добавляется автоматически.')
    if count == 1:
        shape = 'Clear entry, natural ending.'
    elif number == 0:
        shape = 'Establish theme, open ending.'
    elif number == count - 1:
        shape = 'Resolve theme, let final chord decay.'
    else:
        turn = ['develop', 'thin out', 'intensify', 'restate', 'soften', 'suspend', 'expand', 'rebuild']
        shape = f'{turn[((number-1)//len(SHAPES)) % len(turn)]}: {SHAPES[(number-1) % len(SHAPES)]}, open exit.'
    result = f'{RULE} {text} {shape}'
    check(len(result) <= 450, f'Промпт: {len(result)}/450. Сократите описание на {len(result)-450} симв. Запрет вокала сохраняется.')
    return result


def project_plan(project, skip_drafts=False):
    validate(project)
    jobs, scenes = {}, []
    for index, item in enumerate(project['cues']):
        if item.get('draft'):
            check(skip_drafts, f"Окно №{index+1} «{item['title']}» осталось черновиком. Уточните или удалите его перед экспортом.")
            continue
        is_fx = item.get('kind') == 'sfx'
        start = samples(item['start'])
        end = min(samples(item['end']), project['movie']['samples'])
        length = end - start
        overlap = samples(item['overlap'])
        specs = item['sources']
        count = len(specs) or (1 if is_fx else max(1, math.ceil((length - overlap) / (28 * RATE - overlap))))
        check(not is_fx or count == 1, 'Поместите каждый эффект в отдельное окно.')
        total = length + (count - 1) * overlap
        check(count == 1 or length > (count + 1) * overlap, f"{item['title']}: слишком большое перекрытие.")
        parts = []
        cursor = start
        for number in range(count):
            spec = specs[number] if specs else {}
            if isinstance(spec, str):
                spec = {'path': spec}
            check(isinstance(spec, dict), f"{item['title']}: ожидается файл или объект источника.")
            size = (number + 1) * total // count - number * total // count
            if 'duration' in spec:
                size = samples(spec['duration'])
            check(size > (overlap if count > 1 else 0), 'Нулевая или слишком короткая фраза.')
            part = {'start': cursor, 'size': size, 'overlap': overlap if number else 0,
                    'gain_db': bounded(spec.get('gain_db', 0), -60, 15, 'Уровень фразы')}
            if spec.get('path'):
                part['path'] = spec['path']
            else:
                check(spec.get('brief', item['brief']).strip(),
                      f"{item['title']}: подтвердите сцену и задайте музыкальное развитие или выберите файл.")
                check(size <= 30 * RATE, 'Увеличьте число фраз: одна генерация не длиннее 30 с.')
                brief = spec.get('brief', item['brief'])
                if is_fx:
                    text = f'{brief.strip()}. Isolated sound effect only. No music, speech, voices, singing, humming or words.'
                    check(not VOCAL.search(brief) and len(text) <= 450, 'Уберите вокальные указания или сократите описание SFX.')
                    data = {'text': text, 'n_variants': 1, 'duration_seconds': min(30, math.ceil(size / 48) / 1000 + 0.1)}
                else:
                    text = prompt(project['palette'], brief, number, count)
                    duration = max(10000, min(30000, math.ceil(size / 48) + 1900))
                    data = {'prompt': text, 'force_instrumental': True, 'n_variants': 1, 'music_length_ms': duration}
                label = ('fx_' if is_fx else 'm_') + digest(data)[:20]
                kind = 'sfx' if is_fx else 'music'
                jobs[label] = {'id': label, 'payload': {'name': 'CMD_' + label, 'task_type': kind, 'task_data': data}}
                part['order'] = label
            if 'in' in spec:
                part['in'] = samples(spec['in'])
            if is_fx and item.get('source_offset') is not None:
                part['in'] = samples(item['source_offset'])
            parts.append(part)
            cursor += size - overlap
        check(cursor + overlap == end, f"{item['title']}: сумма фраз минус перекрытия не совпадает с окном.")
        scenes.append({'index': index, 'start': start, 'end': end, 'parts': parts, 'cue': item})
    return scenes, jobs


def bank(root, project):
    return root / 'orders' / ('film_' + project['id'])


def pin_sources(root, project):
    changed = copy.deepcopy(project)
    scenes, _ = project_plan(project, skip_drafts=True)
    count = 0
    for scene in scenes:
        if not any('order' in part for part in scene['parts']):
            continue
        item = changed['cues'][scene['index']]
        specs = copy.deepcopy(item['sources']) or [{} for part in scene['parts']]
        for index, part in enumerate(scene['parts']):
            if 'order' not in part:
                continue
            try:
                source = source_path(root, project, part)
            except (FileNotFoundError, ValueError):
                continue
            specs[index]['path'] = str(source.relative_to(root))
            specs[index]['original_order'] = part['order']
            count += 1
        item['sources'] = specs
    return changed, count


def source_path(root, project, part):
    if 'path' in part:
        source = (root / part['path']).resolve()
        check(source.is_file(), f'Нет записи: {source}')
        return source
    label = part['order']
    stage = bank(root, project) / 'audio'
    state = stage / 'orders/lumean' / label / 'state.json'
    check(state.exists(), f'{label}: нет результата Lumean. Подготовьте заказы или выберите местный файл.')
    entry = read(state)
    check(entry['status'] == 'COMPLETE' and len(entry['files']) == 1, f"{label}: статус {entry['status']}, нужен один готовый файл.")
    name, expected = next(iter(entry['files'].items()))
    check(Path(name).name == name, 'Некорректное имя файла в квитанции.')
    source = stage / 'originals/lumean' / label / name
    check(checksum(source) == expected, f'{label}: исходник отличается от квитанции.')
    return source


def batches(root, project):
    scenes, jobs = project_plan(project, skip_drafts=True)
    stage = bank(root, project)
    paths = []
    for kind in ('music', 'sfx'):
        group = [job for job in jobs.values() if job['payload']['task_type'] == kind]
        for pos in range(0, len(group), 20):
            manifest = {'film': stage.name, 'provider': 'lumean', 'items': group[pos:pos + 20]}
            path = stage / 'audio' / (kind + '_' + digest(manifest)[:16] + '.json')
            save(path, manifest)
            paths.append(path)
    save(root / 'plans' / 'spotting.json', {'rate': RATE, 'scenes': scenes, 'unique_requests': len(jobs),
                                          'batches': [str(path.relative_to(root)) for path in paths]})
    return paths


def provider(root, project, action, notify=print, allow_paid=False, limit=0, batch=0):
    check(action in ('plan', 'fetch', 'produce', 'status'), 'Неверный режим Lumean.')
    paths = batches(root, project)
    check(0 <= batch <= len(paths), f'Нет такой партии: {batch}.')
    if batch:
        paths = [paths[batch-1]]
    if not paths:
        notify('Нет заказов: карта пуста или используются только свои записи.')
        return []
    def call(path, verb):
        command = [sys.executable, '-B', str(ADAPTER), verb, str(path)]
        if verb == 'produce':
            command.extend(['--allow-paid', '--wait', '120'])
        return json.loads(run(command, cwd=path.parent.parent))
    states = [call(path, 'plan') for path in paths]
    new = sum(len(state['new']) for state in states)
    notify(f'Lumean · партий: {len(paths)}, новых запросов: {new}')
    if action == 'produce':
        check(allow_paid and 0 <= new <= limit, f'Нужно явное разрешение на {new} новых запросов.')
    if action in ('produce', 'fetch'):
        for index, path in enumerate(paths):
            notify(f'Lumean · {action} · {index+1}/{len(paths)}')
            states[index] = call(path, action)
    return states
