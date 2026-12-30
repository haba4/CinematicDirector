import subprocess
import tempfile
from datetime import datetime
from fractions import Fraction
from pathlib import Path

import numpy as np

from shared.core import NO_WINDOW, RATE, atomic, check, checksum, ff, new_project, run, save, stamp
from music.direction import cue, effect, validate
from montage.edit import MUSIC, SHAPES, approved, edit_key, folder, limits, project, split
from montage.rushes import at, board, canvas, video_filter


def transition(decision):
    check(decision['shape'] in SHAPES and decision['curve'] in ('qsin', 'tri') and decision['music'] in MUSIC,
          'Неизвестный тип склейки, музыки или кривой.')
    for field in ('a_drop', 'b_drop', 'dip_frames'):
        check(type(decision[field]) is int and decision[field] >= 0, f'{field}: нужно целое число кадров ≥ 0.')
    cover = decision['cover']
    check((decision['shape'] == 'cover') == bool(cover), 'Для перебивки задайте cover; для других склеек — null.')
    if cover:
        check(all(type(cover[field]) is int and cover[field] >= 0 for field in ('start', 'before', 'after'))
              and min(cover['before'], cover['after']) > 0, 'Проверьте границы перебивки в кадрах.')
        check(Path(cover['file']).is_file(), 'Файл перебивки не найден.')
    check((decision['shape'] == 'dip') == (decision['dip_frames'] > 0), 'Только для dip задайте dip_frames > 0.')
    check(isinstance(decision.get('sfx', []), list), 'sfx: нужен список звуковых событий.')
    for name in ('music_before_s', 'music_after_s'):
        value = decision.get(name)
        check(value is None or 0 < value < 600, f'{name}: задайте секунды или null.')
    low, high = split(decision['sound_ms'], decision['fade_ms'])
    return {**decision, 'low': low, 'high': high}


def timeline(reel, reports, cuts):
    fps = reel['fps']
    blank = {'low': 0, 'high': 0, 'a_drop': 0, 'b_drop': 0, 'cover': None, 'dip_frames': 0, 'curve': 'tri'}
    joins = [blank] + [transition(cut['decision']) for cut in cuts] + [blank]
    shots, seams = [], []
    cursor = 0
    for index, (clip, info) in enumerate(zip(reel['clips'], reports)):
        incoming, outgoing = joins[index:index+2]
        first, last = incoming['b_drop'], info['frames']-outgoing['a_drop']
        end = cursor+last-first
        title = Path(info['file']).name + ': '
        front = incoming['cover']['after'] if incoming['cover'] else incoming['dip_frames']
        back = outgoing['cover']['before'] if outgoing['cover'] else outgoing['dip_frames']
        check(last-first > front+back, title+'склейки перекрываются или план исчезает.')
        guard = limits(clip, info)
        check(at(first+front, fps) <= round(guard['first_picture']*RATE)+1 and
              at(last-back, fps) >= round(guard['last_picture']*RATE)-1, title+'исчезнет защищённое изображение.')
        base = at(cursor, fps) - at(first, fps)
        begin_sample, end_sample = at(cursor, fps)+incoming['low'], at(end, fps)+outgoing['high']
        fade_in = incoming['high']-incoming['low']
        fade_out = outgoing['high']-outgoing['low']
        check(begin_sample >= 0 and end_sample-begin_sample > fade_in+fade_out, title+'наложение соседних звуковых переходов.')
        check(begin_sample >= base, title+'нет реального начала для J-cut/кроссфейда. Увеличьте b_drop.')
        shortage = max(0, end_sample-base-info['audio_samples'])
        tolerance = at(1, fps)+1 if not outgoing['high'] and not fade_out and last == info['frames'] else 1
        check(shortage <= tolerance, title+'нет реального хвоста для L-cut/кроссфейда. Увеличьте a_drop или проверьте звук.')
        check(begin_sample+fade_in-base <= guard['first_sound']+1 and end_sample-fade_out-base >= guard['last_sound']-1,
              title+'монтаж обрежет или приглушит слово, атаку или защищённый звук. Измените границы.')
        check(info['audio_samples'] - at(info['frames'], fps) <= max(at(1, fps), 2400),
              title+'звук длиннее изображения. Проверьте окончание и синхронизацию исходника.')
        shots.append({'file': info['file'], 'sha256': info['sha256'], 'video_index': info['video_index'], 'in': first, 'out': last,
                      'start': cursor, 'end': end, 'base': base, 'audio_start': begin_sample, 'audio_end': end_sample,
                      'pad_end_samples': shortage, 'fade_in': fade_in, 'fade_out': fade_out,
                      'in_curve': incoming['curve'], 'out_curve': outgoing['curve'], 'cover_in': incoming['cover'],
                      'cover_out': outgoing['cover'], 'dip_in': incoming['dip_frames'], 'dip_out': outgoing['dip_frames']})
        if index < len(cuts):
            reveal = end + (outgoing['cover']['after'] if outgoing['cover'] else 0)
            seams.append({'number': cuts[index]['number'], 'frame': end, 'sample': at(end, fps),
                          'first_b_frame': reveal, 'first_b_sample': at(reveal, fps),
                          'sound_from': at(end, fps)+outgoing['low'], 'sound_until': end_sample,
                          'decision': cuts[index]['decision'], 'key': edit_key(cuts[index])})
        cursor = end
    check(all(0 <= shot['audio_start'] < shot['audio_end'] <= at(cursor, fps) for shot in shots),
          'Звук выходит за границы фильма.')
    for seam, next_shot in zip(seams, shots[1:]):
        frame = seam['decision'].get('reveal_b')
        event = seam['first_b_frame']
        if frame is not None:
            check(type(frame) is int, 'reveal_b — номер кадра раскрытия в исходнике B.')
            event = next_shot['start'] + frame - next_shot['in']
        hidden = next_shot['cover_out']['before'] if next_shot['cover_out'] else 0
        check(seam['first_b_frame'] <= event < next_shot['end']-hidden, 'Раскрытие события B скрыто или вне плана.')
        seam['event_frame'], seam['event_sample'] = event, at(event, fps)
    return {'shots': shots, 'seams': seams, 'frames': cursor, 'samples': at(cursor, fps), 'fps': fps}


def ramp(width, curve):
    phase = np.linspace(0, 1, width, dtype=np.float32) if width > 1 else np.array([.5], np.float32)
    return (np.sin(phase*np.pi/2) if curve == 'qsin' else phase)[:, None]


def soundtrack(root, plan, reports, destination, left, right):
    mix = np.memmap(destination, mode='w+', dtype='<f4', shape=(right-left, 2))
    for shot, info in zip(plan['shots'], reports):
        begin, end = max(left, shot['audio_start']), min(right, shot['audio_end'])
        if begin >= end:
            continue
        source = folder(root, info) / 'mix.f32'
        check(checksum(source) == info['pcm_sha'], f'Повреждён звуковой кэш: {source}')
        raw = np.memmap(source, mode='r', dtype='<f4').reshape(-1, 2)
        data = np.zeros((end-begin, 2), np.float32)
        valid = raw[begin-shot['base']:end-shot['base']]
        data[:len(valid)] = valid
        for origin, width, curve, reverse in [(shot['audio_start'], shot['fade_in'], shot['in_curve'], False),
                                             (shot['audio_end']-shot['fade_out'], shot['fade_out'], shot['out_curve'], True)]:
            start, stop = max(begin, origin), min(end, origin+width)
            if stop > start:
                weights = ramp(width, curve)
                if reverse:
                    weights = weights[::-1]
                data[start-begin:stop-begin] *= weights[start-origin:stop-origin]
        mix[begin-left:end-left] += data
    peak = max(float(np.abs(mix[offset:offset+RATE*20]).max()) for offset in range(0, len(mix), RATE*20))
    mix.flush()
    del mix
    return min(1, .98 / max(peak, 1e-8))


def pieces(plan):
    for shot in plan['shots']:
        incoming, outgoing = shot['cover_in'], shot['cover_out']
        front = incoming['after'] if incoming else 0
        back = outgoing['before'] if outgoing else 0
        yield (shot['file'], str(shot['video_index']), shot['start']+front, shot['end']-back,
               shot['in']+front, shot['dip_in'], shot['dip_out'])
        if outgoing:
            yield (outgoing['file'], 'V:0', shot['end']-back, shot['end']+outgoing['after'], outgoing['start'], 0, 0)


def pipe_piece(writer, args, expected):
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', *map(str, args)],
                              stdout=subprocess.PIPE, stderr=errors, creationflags=NO_WINDOW) as decoder:
            count = 0
            try:
                while block := decoder.stdout.read(1024*1024):
                    writer.write(block)
                    count += len(block)
            finally:
                decoder.stdout.close()
            if decoder.wait():
                errors.seek(0)
                raise ValueError(errors.read().decode('utf-8', 'replace')[-1200:])
        check(count == expected, f'{args[1]}: не хватает кадров или материал изменился. Проверьте перебивку и точки входа.')


def picture(reel, plan, pcm, target, window, final, notify):
    left, right = window
    ratio = 1 if final else min(1, 960/max(reel['width'], reel['height']))
    width, height = [round(reel[axis]*ratio/2)*2 for axis in ('width', 'height')]
    args = ['ffmpeg', '-nostdin', '-y', '-v', 'error', '-f', 'rawvideo', '-pixel_format', 'yuv420p',
            '-video_size', f'{width}x{height}', '-framerate', reel['fps'], '-i', 'pipe:0',
            '-f', 'f32le', '-ar', RATE, '-ac', 2, '-i', pcm, '-map', '0:v', '-map', '1:a', '-c:v', 'libx264',
            '-crf', 15 if final else 20, '-preset', 'veryfast' if final else 'ultrafast', '-pix_fmt', 'yuv420p',
            '-c:a', 'flac', '-sample_fmt', 's32', '-af', f"volume={plan['mix_gain']:.12f}", target]
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(list(map(str, args)), stdin=subprocess.PIPE, stderr=errors, creationflags=NO_WINDOW) as writer:
            try:
                for path, track, start, end, offset, fade_in, fade_out in pieces(plan):
                    begin, finish = max(left, start), min(right, end)
                    if finish <= begin:
                        continue
                    notify(f'Кадры {begin-left}…{finish-left} / {right-left} · {Path(path).name}')
                    filters = [video_filter(reel), f'trim=start_frame={offset}:end_frame={offset+end-start}',
                               'setpts=PTS-STARTPTS', canvas(width, height), 'format=yuv420p']
                    if fade_in:
                        filters.append(f'fade=t=in:s=0:n={fade_in}')
                    if fade_out:
                        filters.append(f'fade=t=out:s={end-start-fade_out}:n={fade_out}')
                    filters.append(f'trim=start_frame={begin-start}:end_frame={finish-start}')
                    decode = ['-i', path, '-map', f'0:{track}', '-vf', ','.join(filters), '-an', '-fps_mode', 'passthrough',
                              '-pix_fmt', 'yuv420p', '-f', 'rawvideo', 'pipe:1']
                    pipe_piece(writer.stdin, decode, (finish-begin)*width*height*3//2)
                writer.stdin.close()
            except (BrokenPipeError, OSError):
                writer.stdin.close()
                if not writer.wait():
                    raise
            if writer.wait():
                errors.seek(0)
                raise ValueError(errors.read().decode('utf-8', 'replace')[-1600:] or 'Ошибка кодирования.')


def verify(path, frames, samples, fps):
    def values(stream, fields):
        return run(['ffprobe', '-v', 'error', '-select_streams', stream, '-show_entries', fields,
                    '-of', 'csv=p=0', path]).strip().splitlines()
    times = np.array(sorted(float(item) for item in values('v:0', 'packet=pts_time')))
    check(len(times) == frames, f'Ожидалось {frames} кадров, получено {len(times)}.')
    delta = np.max(np.abs(times - np.arange(frames)/float(Fraction(fps))))
    check(delta <= 0.00101, f'Отклонение видеочасов {delta:.6f} с.')
    total, drift = 0, 0
    for line in values('a:0', 'frame=pts_time,nb_samples'):
        moment, size = line.split(',')[:2]
        drift = max(drift, abs(float(moment)-total/RATE))
        total += int(size)
    check(total == samples and drift <= 0.00101, f'Ошибка синхронизации звука: {total}/{samples}, {drift:.6f} с.')
    return {'frames': frames, 'samples': total, 'max_video_pts_ms': round(float(delta)*1000, 4),
            'max_audio_pts_ms': round(drift*1000, 4)}


def score_draft(plan):
    windows = []
    for index, seam in enumerate(plan['seams']):
        kind = seam['decision']['music']
        if kind not in ('bridge', 'J', 'L'):
            continue
        left, right = plan['shots'][index:index+2]
        boundary = seam['event_sample']/RATE
        prior, following = at(left['start'], plan['fps'])/RATE, at(right['end'], plan['fps'])/RATE
        start = max(prior + (boundary-prior)*.4, boundary-1.2) if kind == 'J' else prior+(boundary-prior)*.4
        end = min(boundary+(following-boundary)*.6, boundary+1.6) if kind == 'L' else boundary+(following-boundary)*.6
        before, after = seam['decision'].get('music_before_s'), seam['decision'].get('music_after_s')
        if before is not None:
            start = boundary - before
        if after is not None:
            end = boundary + after
        check(prior <= start < boundary < end <= following, f"Стык {seam['number']}: музыкальный мост вне пары сцен.")
        if windows and start <= windows[-1][1]:
            windows[-1][1] = max(windows[-1][1], end)
            windows[-1][2].append(seam['number'])
        else:
            windows.append([start, end, [seam['number']]])
    drafts = []
    for start, end, numbers in windows:
        if end-start < .1:
            continue
        item = cue('Мост · ' + ', '.join(map(str, numbers)), round(start, 6), round(end, 6))
        item.update({'draft': True, 'brief': '', 'seams': numbers, 'fade_in': min(.6, (end-start)/4),
                     'fade_out': min(1.4, (end-start)/4)})
        drafts.append(item)
    for seam in plan['seams']:
        for spec in seam['decision'].get('sfx', []):
            trim = round(spec.get('trim_ms', 0)*48)
            attack = round(spec.get('attack_ms', 0)*48)
            length = round(spec['length_ms']*48)
            check(0 <= trim <= attack < trim+length and length >= 4800, 'SFX: проверьте маркер атаки, срез и длину.')
            start = seam['event_sample']+round(spec.get('offset_ms', 0)*48)-(attack-trim)
            check(0 <= start and start+length <= plan['samples'], 'SFX выходит за границы фильма. Не обрезаю хвост автоматически.')
            item = effect(spec['title'], start/RATE, (start+length)/RATE)
            item.update({'draft': True, 'seams': [seam['number']], 'source_offset': trim/RATE,
                         'brief': spec.get('brief', ''), 'sources': [spec['file']] if spec.get('file') else [],
                         'fade_in': min(.005, (attack-trim)/RATE)})
            drafts.append(item)
    return drafts


def render(root, mode, number=None, notify=print):
    check(mode in ('preview', 'rough', 'lock'), 'Неизвестный режим сборки.')
    reel, reports, cuts = project(root)
    final = mode == 'lock'
    if final:
        pending = [str(cut['number']) for cut in cuts if not approved(cut)]
        check(not pending, 'Нужен просмотр и решение по стыкам: ' + ', '.join(pending))
    if mode == 'preview':
        check(1 <= number <= len(cuts), 'Нет такого стыка.')
        reel['clips'] = reel['clips'][number-1:number+1]
        reports = reports[number-1:number+1]
        cuts = [cuts[number-1]]
    plan = timeline(reel, reports, cuts)
    drafts = score_draft(plan) if mode != 'preview' else []
    fps = reel['fps']
    left, right = 0, plan['frames']
    if mode == 'preview':
        seam = plan['seams'][0]
        center = seam['frame']
        decision = seam['decision']
        cover = decision['cover'] or {'before': 0, 'after': 0}
        context = max(round(float(Fraction(fps))*(3.5+abs(decision['sound_ms'])/1000)),
                      max(cover['before'], cover['after'], decision['dip_frames'])+round(float(Fraction(fps))))
        left, right = max(0, center-context), min(right, center+context)
        output = root / 'reviews' / f'{number:04}'
    else:
        output = root / mode / datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    output.mkdir(parents=True, exist_ok=True)
    target = output / ('Picture.mkv' if final else 'Review.mkv')
    start, end = at(left, fps), at(right, fps)
    plan.update({'mode': mode, 'view_in': left, 'view_out': right, 'rate': RATE})
    plan['source_stamps'] = [stamp(Path(info['file'])) for info in reports]
    notify('Проверка исходников и сборка синхронного звука…')
    for info in reports:
        check(checksum(Path(info['file'])) == info['sha256'], f"Изменён исходник {info['file']}")
    with tempfile.TemporaryDirectory(dir=output) as temporary, atomic(target) as temp:
        pcm = Path(temporary) / 'mix.f32'
        plan['mix_gain'] = soundtrack(root, plan, reports, pcm, start, end)
        picture(reel, plan, pcm, temp, (left, right), final, notify)
        notify('Контроль видеочасов и декодированного звука…')
        qc = verify(temp, right-left, end-start, fps)
        check(all(edit_key(cut) == seam['key'] for cut, seam in zip(cuts, plan['seams'])), 'Перебивка изменилась.')
        check(all(stamp(Path(info['file'])) == initial for info, initial in zip(reports, plan['source_stamps'])),
              'Исходный материал изменился во время сборки.')
    save(output / 'edit.json', plan)
    save(output / 'QC.json', qc)
    if mode == 'preview':
        stride = max(1, round(float(Fraction(fps))*.12))
        chosen = sorted({frame-left for frame in [center-1-step*stride for step in range(8)]+[center+step*stride for step in range(8)]
                         if left <= frame < right})
        board(target, output / 'seam.jpg', chosen)
        ff('-i', target, '-map', '0:a:0', '-c:a', 'pcm_s24le', output / 'listen.wav')
        save(output / 'preview.json', {'key': seam['key'], 'cut_frame': center-left, 'cut_sample': seam['sample']-start})
    if final:
        score_root = output / 'Score'
        music = new_project(score_root, target)
        music['movie'].update({'samples': plan['samples'], 'duration': plan['samples']/RATE})
        music['cues'] = drafts
        validate(music)
        save(score_root / 'project.json', music)
        save(score_root / 'seams.json', plan['seams'])
    return target
