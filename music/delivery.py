import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from shared.core import NO_WINDOW, RATE, atomic, check, ff, probe, samples, save, stamp
from shared.listening import analyze, meter
from music.score import blocks, edit_list, resolve


def write_stem(target, pieces, length):
    with atomic(target) as temp:
        args = ['ffmpeg', '-v', 'error', '-nostdin', '-y', '-f', 'f32le', '-ar', str(RATE), '-ac', '2',
                '-i', 'pipe:0', '-c:a', 'pcm_f32le', '-rf64', 'auto', str(temp)]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW) as proc:
            try:
                with proc.stdin:
                    for path in pieces:
                        with path.open('rb') as source:
                            shutil.copyfileobj(source, proc.stdin, 1024 * 1024)
            except BrokenPipeError:
                raise ValueError(proc.stderr.read().decode('utf-8', 'replace')) from None
            check(proc.wait() == 0, proc.stderr.read().decode('utf-8', 'replace'))
        check(probe(temp)['streams'][0]['duration_ts'] == length, 'Длина WAV не соответствует монтажному плану.')


def mixdown(movie, stem, effects, path, left, length, ceiling):
    inputs = ['-copyts']
    if left:
        inputs += ['-ss', max(0, left/RATE + movie['offset'] - 2)]
    inputs += ['-i', movie['source'], '-i', stem]
    if effects:
        inputs += ['-i', effects]
    at = movie['start'] + left / RATE
    layout = movie['layout']
    mapping = '|'.join(f'c{index}=c{index}' if index < 2 else f'c{index}=0*c0' for index in range(movie['channels']))
    music_filter = f'pan={layout}|{mapping}' if movie['channels'] > 2 else 'anull'
    layer = f'[2:a:0]{music_filter},asetpts=PTS-STARTPTS[fx];' if effects else ''
    combine = '[base][score][fx]amix=inputs=3' if effects else '[base][score]amix=inputs=2'
    graph = (f"[0:a:{movie['track']}]asetpts=PTS-({at:.9f})/TB,aresample=48000:async=1:first_pts=0,"
             f'aformat=sample_fmts=fltp:channel_layouts={layout},apad=whole_len={length},atrim=end_sample={length}[base];'
             f'[1:a:0]{music_filter},asetpts=PTS-STARTPTS[score];'
             f'{layer}{combine}:duration=first:normalize=0,'
             f'alimiter=limit={10**(ceiling/20)}:level=false:latency=true:attack=5:release=100,'
             f'atrim=end_sample={length}[mix]')
    with atomic(path) as temp:
        ff(*inputs, '-filter_complex', graph, '-map', '[mix]', '-c:a', 'pcm_f32le', '-rf64', 'auto', temp)
        check(probe(temp)['streams'][0]['duration_ts'] == length, 'Ошибка длины микса.')


def mux(movie, mixed, target, gain, left, length, final):
    source = movie['source']
    if not final:
        ff('-ss', left/RATE + movie['offset'], '-i', source, '-i', mixed,
           '-map', f"0:{movie['video_index']}", '-map', '1:a:0', '-t', length/RATE, '-map_chapters', '-1',
           '-vf', 'scale=w=min(1280\\,iw):h=-2,format=yuv420p', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', 18,
           '-c:a', 'aac', '-b:a', '256k', '-af', f'volume={gain}dB', target)
        return
    streams = probe(source)['streams']
    mapping = ['-map', f"0:{movie['video_index']}", '-map', '1:a:0', '-map', '0:a']
    subtitles = [stream for stream in streams if stream['codec_type'] == 'subtitle']
    for stream in subtitles:
        mapping += ['-map', f"0:{stream['index']}"]
    codecs = ['-c', 'copy', '-c:a:0', 'flac', '-sample_fmt:a:0', 's32']
    for index, stream in enumerate(subtitles):
        if stream['codec_name'] in ('mov_text', 'text', 'webvtt'):
            codecs += [f'-c:s:{index}', 'srt']
    for index, stream in enumerate([entry for entry in streams if entry['codec_type'] == 'audio']):
        codecs += [f'-disposition:a:{index+1}', '-default']
    ff('-copyts', '-start_at_zero', '-i', source, '-itsoffset', movie['offset'], '-i', mixed,
       *mapping, '-map', '0:t?', '-map_metadata', '0', '-map_chapters', '0', *codecs,
       '-filter:a:0', f'volume={gain}dB', '-metadata:s:a:0', 'title=Cinematic Director | Mix',
       '-disposition:a:0', 'default', '-max_muxing_queue_size', 8192, target)


def render(root, project, notify=print, preview=None, stem_only=False):
    movie, mix = project['movie'], project['mix']
    check(stamp(Path(movie['source'])) == movie['identity'], 'Исходный файл изменён. Откройте проект заново.')
    final = preview is None
    left, right = (0, movie['samples']) if final else (samples(preview[0]), min(samples(preview[1]), movie['samples']))
    check(0 <= left < right <= movie['samples'], 'Неверный диапазон просмотра.')
    length = right - left
    events, pending = resolve(root, project, left, right, final, notify)
    analysis = analyze(root, project, notify)
    music = [event for event in events if event['kind'] == 'music']
    effects = [event for event in events if event['kind'] == 'sfx']
    reserve = int(movie['identity'][1] * 1.1) if final and not stem_only else 0
    check(shutil.disk_usage(root).free > length * (16 + 16*bool(effects) + movie['channels'] * 7) + 100_000_000 + reserve,
          'Недостаточно места для временных дорожек и WAV.')
    folder = root / ('exports' if final else 'previews') / datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    folder.mkdir(parents=True)
    stem = folder / 'Music.wav'
    report = {'kind': 'final' if final else 'unapproved_preview', 'start_sample': left, 'samples': length,
              'rate': RATE, 'pending': pending, 'edits': edit_list(events), 'analysis_key': analysis['key'], 'mix': mix}
    save(folder / 'edit.json', report)
    save(folder / 'project.json', project)
    write_stem(stem, blocks(root, music, analysis['speech'], mix, left, right, notify), length)
    fx_path = folder / 'SFX.wav' if effects else None
    if effects:
        write_stem(fx_path, blocks(root, effects, [], {}, left, right, notify, 'sfx'), length)
    if stem_only:
        notify('Измерение музыкальной дорожки…')
        report['stem'] = meter(['-i', stem])
        if effects:
            report['effects'] = meter(['-i', fx_path])
        save(folder / 'QC.json', report)
        return stem
    mixed = folder / 'mix.tmp.wav'
    ceiling = float(mix['ceiling'])
    notify('Сведение с оригинальной дорожкой…')
    mixdown(movie, stem, fx_path, mixed, left, length, ceiling)
    target = folder / ('Film.mkv' if final else 'Review.mp4')
    notify('Контроль громкости и пиков…')
    report['pre_master'] = meter(['-i', mixed])
    trim = min(0, ceiling - report['pre_master']['peak_dbtp'] - 0.15)
    report['master_gain_db'] = round(trim, 3)
    notify('Сборка фильма без перекодирования изображения…' if final else 'Предпросмотр…')
    with atomic(target) as temp:
        mux(movie, mixed, temp, trim, left, length, final)
        result = probe(temp)
        video = next(stream for stream in result['streams'] if stream['codec_type'] == 'video')
        audio = [stream for stream in result['streams'] if stream['codec_type'] == 'audio']
        report['video_codec'] = video['codec_name']
        report['audio_streams'] = len(audio)
        if final:
            check(video['codec_name'] == movie['video_codec'] and len(audio) >= 2, 'Не сохранены дорожки мастера.')
            check(abs(float(audio[0]['start_time']) - float(video['start_time'])) < 0.003, 'Смещение нового микса относительно видео.')
            notify('Проверка декодированного финального микса…')
            report['delivered_mix'] = meter(['-i', temp, '-map', '0:a:0'])
            check(report['delivered_mix']['peak_dbtp'] <= ceiling + 0.1, 'Превышен предел true peak.')
            check(stamp(Path(movie['source'])) == movie['identity'], 'Исходник изменён во время экспорта.')
    mixed.unlink()
    save(folder / 'QC.json', report)
    return target
