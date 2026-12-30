import csv
import functools
import re
import tempfile
from fractions import Fraction
from pathlib import Path

import numpy as np

from shared.core import HOME, RATE, VENDOR, atomic, check, checksum, digest, ff, inspect_movie, probe, read, save, stamp
from shared.listening import merge_ranges, network, subtitle_ranges, vad

VIDEO = {'.mp4', '.m4v', '.mov', '.mkv', '.webm', '.avi'}
VISION = HOME / 'montage/models/vision'
ASR = HOME / 'montage/models/asr'


def at(frame, fps, rate=RATE):
    return round(Fraction(frame * rate, 1) / Fraction(fps))


def video_filter(reel):
    return f"setpts=PTS-STARTPTS,fps={reel['fps']}:round=near"


def canvas(width, height):
    return (f'scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2:reset_sar=1,'
            f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1')


def initialize(root, folder):
    folder = folder.resolve(strict=True)
    check(not root.exists() or not any(root.iterdir()), 'Для монтажного проекта нужна пустая папка.')
    paths = sorted((path for path in folder.iterdir() if path.is_file() and path.suffix.lower() in VIDEO),
                   key=lambda path: [int(part) if part.isdigit() else part.casefold() for part in re.split(r'(\d+)', path.name)])
    check(len(paths) >= 2, 'Нужны минимум два видео в одной папке.')
    first = next(stream for stream in probe(paths[0])['streams'] if stream['codec_type'] == 'video'
                 and not stream.get('disposition', {}).get('attached_pic'))
    fps = first['r_frame_rate']
    check(1 <= Fraction(fps) <= 120, 'Проверьте частоту кадров первого ролика.')
    width, height = first['width'], first['height']
    if any(entry.get('rotation', 0) % 180 for entry in first.get('side_data_list', [])):
        width, height = height, width
    clips = []
    for path in paths:
        prompt = path.with_suffix('.txt')
        subs = next((path.with_suffix(ext) for ext in ('.srt', '.vtt') if path.with_suffix(ext).is_file()), None)
        clips.append({'file': str(path), 'track': 0, 'prompt': prompt.read_text(encoding='utf-8-sig') if prompt.is_file() else '',
                      'subtitles': str(subs) if subs else '', 'location': '', 'beat': '', 'anchors_en': [],
                      'relation': 'unknown', 'protect_audio': [], 'protect_picture': []})
    root.mkdir(parents=True, exist_ok=True)
    save(root / 'reel.json', {'version': 1, 'fps': fps, 'width': width + width % 2, 'height': height + height % 2,
                              'language': '', 'transcribe': True, 'clips': clips})
    return root / 'reel.json'


@functools.lru_cache(maxsize=1)
def transcriber():
    from faster_whisper import WhisperModel
    return WhisperModel(str(ASR), device='cpu', compute_type='int8', local_files_only=True, cpu_threads=4)


def acoustics(mono):
    with (VENDOR / 'yamnet_class_map.csv').open(encoding='utf-8') as table:
        labels = [row['display_name'] for row in csv.DictReader(table)]
    events = []
    for start in range(0, len(mono), 384000):
        scores = network('yamnet.onnx').run(['output_0'], {'waveform': mono[start:start+399360]})[0]
        for index, row in enumerate(scores[:50]):
            top = int(row.argmax())
            if row[top] >= 0.18:
                events.append([round(start/16000 + index*0.48, 3), labels[top], round(float(row[top]), 3)])
    return events


def listen(folder, reel, clip, info, duration, temporary):
    source = info['source']
    pcm = folder / 'mix.f32'
    with atomic(pcm) as output:
        ff('-copyts', '-i', source, '-map', f"0:a:{clip['track']}", '-af',
           f"asetpts=PTS-({info['start']})/TB,aresample=48000:async=1:first_pts=0", '-ac', 2, '-f', 'f32le', output)
    audio = np.memmap(pcm, mode='r', dtype='<f4').reshape(-1, 2)
    check(len(audio) and np.isfinite(audio).all(), f'{source}: пустой или повреждённый звук.')
    guide = temporary / 'mono.f32'
    ff('-f', 'f32le', '-ar', RATE, '-ac', 2, '-i', pcm, '-ar', 16000, '-ac', 1, '-f', 'f32le', guide)
    mono = np.fromfile(guide, dtype='<f4')
    detected = vad(mono)
    spans = list(detected)
    words = []
    if reel['transcribe'] and spans:
        segments, _ = transcriber().transcribe(mono, language=reel['language'] or None, beam_size=3,
                                              word_timestamps=True, condition_on_previous_text=False)
        for segment in segments:
            for word in segment.words or []:
                if not any(left-.15 < word.end and right+.15 > word.start for left, right in detected):
                    continue
                words.append([round(word.start, 3), round(word.end, 3), word.word, round(word.probability, 3)])
                spans.append((word.start - 0.06, word.end + 0.09))
    if clip['subtitles']:
        spans.extend(subtitle_ranges(Path(clip['subtitles'])))
    blocks = np.pad(audio, ((0, -len(audio) % 480), (0, 0))).reshape(-1, 960)
    levels = 10 * np.log10(np.mean(blocks * blocks, axis=1) + 1e-10)
    attacks = []
    for index in np.flatnonzero(levels > -33):
        if index > 0 and levels[index] - np.median(levels[max(0, index-8):index]) > 12:
            attacks.append((index/100 - 0.035, index/100 + 0.18))
    length = max(duration, len(audio)/RATE)
    return {'audio_samples': len(audio), 'speech': merge_ranges(spans, length), 'words': words,
            'attacks': merge_ranges(attacks, length), 'events': acoustics(mono),
            'rms_10ms': [round(float(level), 1) for level in levels], 'pcm_sha': checksum(pcm)}


@functools.lru_cache(maxsize=1)
def tokenizer():
    from tokenizers import Tokenizer
    encoder = Tokenizer.from_file(str(VISION / 'tokenizer.json'))
    encoder.enable_padding(pad_id=49407)
    encoder.enable_truncation(max_length=77)
    return encoder


def recognize(images, frames, clip, folder):
    anchors = clip['anchors_en'] or ([clip['prompt']] if re.search('[a-zA-Z]{4}', clip['prompt']) else [])
    check(isinstance(anchors, list) and len(anchors) <= 32, 'anchors_en: до 32 коротких описаний кадров.')
    labels = ['a close up shot of a face', 'a medium shot of a person', 'a wide establishing shot', 'a detail of an object']
    encoded = tokenizer().encode_batch(labels + anchors)
    inputs = {'input_ids': np.array([item.ids for item in encoded], np.int64),
              'attention_mask': np.array([item.attention_mask for item in encoded], np.int64)}
    rows = np.linspace(0, images.shape[1]-1, 224).round().astype(int)
    cols = np.linspace(0, images.shape[2]-1, 224).round().astype(int)
    evidence, vectors = [], []
    session = network(VISION / 'model_quantized.onnx')
    for start in range(0, len(frames), 6):
        batch = frames[start:start+6]
        pixels = images[batch][:, rows][:, :, cols].astype(np.float32) / 255
        normalized = (pixels - [.48145466, .4578275, .40821073]) / [.26862954, .26130258, .27577711]
        inputs['pixel_values'] = np.ascontiguousarray(normalized.transpose(0, 3, 1, 2), np.float32)
        scores, embeddings = session.run(['logits_per_image', 'image_embeds'], inputs)
        for frame, row, vector in zip(batch, scores, embeddings):
            evidence.append({'frame': frame, 'framing_hint': labels[int(row[:4].argmax())],
                             'anchor_logits': [round(float(value), 2) for value in row[4:]]})
            vectors.append(vector / max(np.linalg.norm(vector), 1e-8))
    np.save(folder / 'vectors.npy', np.stack(vectors))
    return evidence


def board(source, output, frames, dimensions=None):
    size = ['-f', 'rawvideo', '-pix_fmt', 'rgb24', '-video_size', dimensions] if dimensions else []
    chosen = '+'.join(f'eq(n,{frame})' for frame in frames)
    draw = r"drawtext=fontfile='C\:/Windows/Fonts/arial.ttf':text='%{n}':fontsize=16:fontcolor=white:box=1:boxcolor=black@0.7:x=5:y=4"
    filters = f"{canvas(320,180)},{draw},select='{chosen}',tile=4x{(len(frames)+3)//4}:padding=2:margin=2"
    ff(*size, '-i', source, '-vf', filters, '-frames:v', 1, '-q:v', 2, output)
    check(output.is_file() and output.stat().st_size, 'Не удалось извлечь кадры.')


def watch(folder, reel, clip, info, temporary):
    rate = float(Fraction(reel['fps']))
    width, height = (256, 144) if reel['width'] >= reel['height'] else (144, 256)
    source = temporary / 'video.rgb'
    ff('-i', info['source'], '-map', f"0:{info['video_index']}", '-vf', f'{video_filter(reel)},{canvas(width, height)}',
       '-an', '-pix_fmt', 'rgb24', '-f', 'rawvideo', source)
    check(source.stat().st_size > 0, 'Не получены кадры.')
    images = np.memmap(source, mode='r', dtype=np.uint8).reshape(-1, height, width, 3)
    count = len(images)
    check(count >= 3, 'Слишком короткий план.')
    step = max(1, round(rate * 0.20))
    edge = list(range(0, min(count, round(rate * 1.6)), step))
    frames = sorted(set(edge + [count-1-index for index in edge] + list(range(0, count, max(1, round(rate*1.5))))))
    evidence = recognize(images, frames, clip, folder)
    for page, start in enumerate(range(0, len(frames), 32), 1):
        board(source, folder / f'frames-{page:02}.jpg', frames[start:start+32], f'{width}x{height}')
    small = images[:, ::4, ::4].astype(np.float32)
    luma = small @ np.array([.299, .587, .114], dtype=np.float32)
    difference = np.abs(np.diff(luma, axis=0)).mean(axis=(1, 2))
    edges = min(count, round(rate*1.6)+4)
    np.save(folder / 'edges.npy', np.stack([small[:edges], small[-edges:]]).astype(np.uint8))
    return {'frames': count, 'video_index': info['video_index'], 'vision': evidence,
            'internal_cuts_hint': (np.flatnonzero(difference > 40)+1).tolist(),
            'luma': luma.mean(axis=(1, 2)).round(1).astype(float).tolist(),
            'motion': [0] + [round(float(value), 2) for value in difference]}


def signature(reel, clip):
    return digest([5, {key: value for key, value in reel.items() if key != 'clips'}, clip,
                   stamp(Path(clip['file'])), stamp(Path(clip['subtitles'])) if clip['subtitles'] else None])


def inspect(root, reel, clip):
    key = signature(reel, clip)
    folder = root / 'rushes' / key[:16]
    report = folder / 'analysis.json'
    if report.exists() and all((folder / filename).is_file() for filename in ('mix.f32', 'vectors.npy', 'edges.npy', 'frames-01.jpg')):
        result = read(report)
        if result['key'] == key:
            return result
    folder.mkdir(parents=True, exist_ok=True)
    info = inspect_movie(Path(clip['file']), clip['track'])
    check(info['channels'] == 2, 'Монтаж сцен поддерживает mono/stereo. Не свожу многоканальный звук без согласования.')
    check(info['duration'] <= 300, 'Разделите исходный план длиннее пяти минут перед анализом.')
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        visuals = watch(folder, reel, clip, info, Path(temp))
        duration = at(visuals['frames'], reel['fps']) / RATE
        sound = listen(folder, reel, clip, info, duration, Path(temp))
    result = {'key': key, 'file': clip['file'], 'sha256': checksum(Path(clip['file'])), 'duration': duration,
              'prompt': clip['prompt'], 'anchors_en': clip['anchors_en'], **visuals, **sound}
    check(signature(reel, clip) == key, 'Исходный материал изменился во время анализа.')
    save(report, result)
    return result
