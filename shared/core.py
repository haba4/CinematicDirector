from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

import numpy as np

HOME = Path(__file__).resolve().parents[1]
VENDOR = HOME / 'shared' / 'vendor'
RATE = 48000
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
MEDIA = {'.wav', '.mp3', '.mp4', '.m4a', '.flac', '.ogg', '.aac', '.opus', '.aiff', '.mkv', '.mov'}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


@contextlib.contextmanager
def atomic(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent, suffix=path.suffix)
    os.close(descriptor)
    temp = Path(name)
    try:
        yield temp
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def save(path, value):
    with atomic(path) as temp:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def stamp(path):
    info = path.stat()
    return [str(path.resolve()), info.st_size, info.st_mtime_ns]


def run(args, cwd=None, log=False):
    result = subprocess.run(list(map(str, args)), cwd=cwd, capture_output=True, creationflags=NO_WINDOW,
                            env={**os.environ, 'PYTHONUTF8': '1'})
    errors = result.stderr.decode('utf-8', 'replace')
    if result.returncode:
        raise ValueError((errors or result.stdout.decode('utf-8', 'replace'))[-1800:] or f'Ошибка: {args[0]}')
    return errors if log else result.stdout.decode('utf-8', 'replace')


def ff(*args, log=False):
    return run(['ffmpeg', '-nostdin', '-hide_banner', '-nostats', '-y', '-v', 'info' if log else 'error', *args], log=log)


def probe(path):
    return json.loads(run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-show_chapters', '-of', 'json', path]))


def seconds(value):
    fields = str(value).strip().replace(',', '.').split(':')
    check(1 <= len(fields) <= 3, f'Неверный таймкод: {value}')
    total = 0.0
    for index, field in enumerate(fields):
        number = float(field)
        check(math.isfinite(number) and number >= 0 and (not index or number < 60), f'Неверное время: {value}')
        total = total * 60 + number
    return total


def clock(value):
    whole, ms = divmod(round(value * 1000), 1000)
    minutes, secs = divmod(whole, 60)
    return f'{minutes//60:02}:{minutes%60:02}:{secs:02}.{ms:03}'


def samples(value):
    return round(seconds(value) * RATE)


def bounded(value, low, high, label):
    number = float(value)
    check(low <= number <= high, f'{label}: допустимо от {low} до {high}')
    return number


def inspect_movie(path, track=0):
    data = probe(path)
    video = next((stream for stream in data['streams'] if stream['codec_type'] == 'video'
                  and not stream.get('disposition', {}).get('attached_pic')), None)
    tracks = [stream for stream in data['streams'] if stream['codec_type'] == 'audio']
    check(video is not None and 0 <= track < len(tracks), 'Нужен фильм с изображением и выбранной аудиодорожкой.')
    audio = tracks[track]
    origin = float(video.get('start_time', 0))
    duration = float(video.get('duration', 0))
    if not duration and video.get('tags', {}).get('DURATION'):
        duration = seconds(video['tags']['DURATION']) - origin
    if duration <= 0:
        duration = float(data['format'].get('duration', 0)) - max(0, origin)
    check(duration > 0, 'Нет длительности изображения.')
    layout = audio.get('channel_layout', '')
    if audio['channels'] <= 2:
        layout = 'stereo'
    check(layout in ('stereo', '5.1', '5.1(side)', '7.1'), 'Поддерживаются mono, stereo, 5.1 и 7.1. Выберите другую дорожку.')
    chapters = [{'time': round(float(chapter['start_time']) - origin, 6), 'name': chapter.get('tags', {}).get('title', '')}
                for chapter in data.get('chapters', [])]
    return {'source': str(path), 'identity': stamp(path), 'track': track, 'channels': max(2, audio['channels']),
            'layout': layout, 'video_index': video['index'], 'video_codec': video['codec_name'],
            'start': origin, 'offset': origin - float(data['format'].get('start_time', 0)),
            'duration': duration, 'samples': round(duration * RATE), 'chapters': chapters}


def new_project(root, movie, track=0):
    root.mkdir(exist_ok=True, parents=True)
    check(not (root / 'project.json').exists(), 'Здесь уже есть проект. Откройте его или выберите новую папку.')
    check(not any((root / name).exists() for name in ('cache', 'orders', 'exports', 'plans')), 'Выберите другую папку проекта.')
    info = inspect_movie(Path(movie).resolve(), track)
    project = {'version': 1, 'id': uuid.uuid4().hex[:12], 'movie': info,
               'palette': 'Original cinematic score. Cohesive chamber ensemble, warm low strings and sparse felt piano; restrained dynamics.',
               'mix': {'music_lufs': -26, 'duck_db': 8, 'speech': 'vad', 'subtitles': '',
                       'attack': 0.18, 'release': 0.65, 'ceiling': -1.5}, 'cues': []}
    save(root / 'project.json', project)
    return project


def load(root):
    project = read(root / 'project.json')
    check(project['version'] == 1 and re.fullmatch('[a-f0-9]{12}', project['id']), 'Неверная версия или ID проекта.')
    movie = project['movie']
    check(stamp(Path(movie['source'])) == movie['identity'], 'Исходный фильм изменён или перемещён. Создайте новый проект.')
    return project
