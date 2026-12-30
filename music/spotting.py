import re

import numpy as np

from shared.core import check, digest, ff, read, save
from music.direction import cue
from shared.listening import analyze


def detect(root, project, notify=print):
    movie = project['movie']
    key = digest([movie['identity'], movie['video_index'], 1])
    file = root / 'plans' / 'cuts.json'
    if file.exists() and (record := read(file)).get('key') == key:
        return record['times']
    notify('Поиск смен планов · анализ уменьшенного изображения…')
    text = ff('-i', movie['source'], '-map', f"0:{movie['video_index']}", '-vf',
              "setpts=PTS-STARTPTS,fps=4,scale=192:108,select='gt(scene,0.30)',showinfo", '-an', '-f', 'null', '-', log=True)
    times = [float(value) for value in re.findall(r'pts_time:\s*([0-9.]+)', text)]
    save(file, {'key': key, 'times': times, 'precision': 0.25})
    return times


def make_draft(root, project, notify=print):
    check(not project['cues'], 'Черновая разметка доступна только при пустой карте.')
    analysis = analyze(root, project, notify)
    cuts = detect(root, project, notify)
    movie = project['movie']
    duration = movie['samples'] / 48000
    chapters = sorted({chapter['time'] for chapter in movie['chapters'] if 0 < chapter['time'] < duration})
    anchors = [(moment, 4) for moment in chapters] + [(moment, 1.1) for moment in cuts]
    speech = analysis['speech']
    for previous, following in zip(speech, speech[1:]):
        if following[0] - previous[1] >= 1:
            anchors.append(((following[0]+previous[1])/2, 2.2))
    anchors.sort()
    levels = np.array(analysis['levels_db'])
    start, scenes = 0, []
    while start < duration - 0.2:
        limit = min(start + 135, duration)
        candidates = [(moment, weight) for moment, weight in anchors if start + 32 <= moment <= limit]
        if duration - start < 96:
            end = duration
        elif candidates:
            end = max(candidates, key=lambda pair: pair[1] - abs(pair[0] - start - 80) / 36)[0]
        else:
            segment = levels[int((start+55)*4):int((start+110)*4)]
            end = min(duration, start + 55 + int(np.argmin(segment)) / 4 if segment.size else start + 90)
        occupancy = sum(max(0, min(end, after) - max(start, before)) for before, after in speech) / (end-start)
        name = next((chapter['name'] for chapter in movie['chapters'] if abs(chapter['time']-start)<0.05), '')
        scene = cue(name or f'Эпизод {len(scenes)+1:02}', round(start, 6), round(end, 6))
        scene['gain_db'] = -3 if occupancy > 0.65 else 0
        scene['brief'] = ''
        scene['draft'] = True
        scene['speech_ratio'] = round(occupancy, 3)
        if end-start < 2:
            scene['fade_in'] = scene['fade_out'] = round((end-start) / 4, 5)
        scenes.append(scene)
        start = end
    check(scenes, 'Слишком короткая запись.')
    return scenes
