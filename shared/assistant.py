import importlib
import shutil
import sys
from collections import Counter
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


def doctor():
    tools = {name: shutil.which(name) for name in ('ffmpeg', 'ffprobe')}
    problems = [name for name, path in tools.items() if not path]
    modules = {}
    for name in ('tkinter', 'winsound', 'numpy', 'onnxruntime', 'faster_whisper', 'tokenizers',
                 'music.cli', 'music.studio', 'montage.conform', 'montage.cutroom'):
        try:
            module = importlib.import_module(name)
            modules[name] = getattr(module, '__version__', 'OK')
        except Exception as error:
            problems.append(f'{name}: {error}')
    files = ['shared/vendor/silero_vad.onnx', 'shared/vendor/yamnet.onnx', 'shared/vendor/yamnet_class_map.csv',
             'shared/icons/audio-lines.png', 'montage/models/vision/model_quantized.onnx',
             'montage/models/vision/tokenizer.json', 'music/Lumean/run.py', 'music/Lumean/Provider/__main__.py',
             'AGENTS.md', 'README_RU.md', 'docs/ASTRA_RU.md', 'docs/HANDOFF_TEMPLATE_RU.md', 'docs/VERIFICATION_RU.md',
             'shared/README_RU.md', 'music/README_RU.md', 'music/FUNCTIONS_RU.md', 'montage/README_RU.md', 'montage/FUNCTIONS_RU.md']
    files.extend('montage/models/asr/'+name for name in ('model.bin', 'config.json', 'vocabulary.txt', 'tokenizer.json'))
    problems.extend(name for name in files if not (BASE/name).is_file() or not (BASE/name).stat().st_size)
    return {'ok': not problems, 'root': str(BASE), 'python': sys.version.split()[0], 'tools': tools,
            'imports': modules, 'problems': problems, 'guide': str(BASE/'AGENTS.md'),
            'scope': 'Импорты, наличие программ и ресурсов. Без рендера, сетевых запросов и проверки аккаунта.'}


def montage_status(root):
    from montage.edit import approved, edit_key, project, settings
    from shared.core import read
    reel = settings(root)
    state = {'module': 'montage', 'clips': len(reel['clips']), 'fps': reel['fps'], 'guide': str(BASE/'montage/README_RU.md')}
    if not (root/'cuts.json').exists():
        return {**state, 'next': 'Проверить порядок, промпты и дорожки reel.json → montage scan.'}
    try:
        _, reports, cuts = project(root)
        pending = [cut['number'] for cut in cuts if not approved(cut)]
        state.update({'cuts': len(cuts), 'approved': len(cuts)-len(pending), 'pending': pending})
        if pending:
            number = pending[0]
            state['next'] = f'Изучить montage show <проект> {number}, затем проверить preview со звуком.'
            state['review_folder'] = str(root/'reviews'/f'{number:04}')
        else:
            state['next'] = 'Проверить rough целиком перед montage lock. Повторный lock создаёт новую версию.'
        keys = [edit_key(cut) for cut in cuts]
        sources = [info['sha256'] for info in reports]
        matches = []
        for path in sorted((root/'lock').glob('*/Score/project.json'), reverse=True):
            version = path.parent.parent
            if not all((version/name).is_file() for name in ('edit.json', 'Picture.mkv', 'QC.json')):
                continue
            plan = read(version/'edit.json')
            if ([seam['key'] for seam in plan['seams']] == keys
                    and [shot['sha256'] for shot in plan['shots']] == sources):
                matches.append(str(path.parent))
        state['matching_scores'] = matches
        if len(matches) == 1:
            state['matching_score'] = matches[0]
        if matches and not pending:
            state['next'] = 'Сверить рабочую версию с пользователем или HANDOFF.md и вызвать status для выбранного Score; не делать init.'
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        state.update(ok=False, problem=str(error), next='Сверить источники, перебивки и карту. Исправить причину перед повторным scan.')
    return state


def music_status(root):
    from music.direction import bank, project_plan, source_path
    from shared.core import checksum, load, read
    from shared.listening import reviews
    if root.parent.name.casefold() in ('exports', 'previews') and (root/'edit.json').is_file():
        original = root.parent.parent/'project.json'
        state = {'ok': False, 'module': 'music', 'guide': str(BASE/'music/README_RU.md'),
                 'problem': 'Это сохранённый снимок экспорта или превью, а не рабочая карта.',
                 'next': 'Уточнить путь к рабочему проекту. Не создавать новые заказы по снимку.'}
        if original.is_file() and read(original).get('id') == read(root/'project.json').get('id'):
            state.update(working_project=str(original), next='Сверить версию и выполнить status для working_project.')
        return state
    project = load(root)
    cues = project['cues']
    drafts = [index for index, item in enumerate(cues, 1) if item.get('draft')]
    scenes, jobs = project_plan(project, skip_drafts=True)
    journal = bank(root, project)/'audio/orders/lumean'
    states = Counter()
    for label in jobs:
        entry = journal/label/'state.json'
        states[read(entry)['status'] if entry.exists() else 'NO_JOURNAL'] += 1
    decisions = reviews(root)
    assets, missing = {}, set()
    for scene in scenes:
        for part in scene['parts']:
            try:
                path = source_path(root, project, part)
                if path not in assets:
                    assets[path] = decisions.get(checksum(path), {}).get('decision', 'pending')
            except (ValueError, OSError) as error:
                missing.add(str(error))
    if any(name not in ('COMPLETE', 'NO_JOURNAL', 'ACCEPTED') for name in states):
        step = 'Остановиться и сверить журнал Lumean. Не отправлять повторно.'
    elif states['ACCEPTED']:
        step = 'Есть принятые заказы. Сверить партию, для получения использовать music fetch, не produce.'
    elif not cues:
        step = 'Изучить фильм и music analyze; затем ручная карта или music draft.'
    elif drafts:
        step = 'Уточнить или убрать черновики. Не считать их готовыми к заказу.'
    elif missing:
        step = 'Сверить файлы и локальный music plan. Не создавать заказы без нового разрешения.'
    elif 'reject' in assets.values():
        step = 'Заменить отклонённые записи.'
    elif 'pending' in assets.values():
        step = 'Выполнить music inspect и прослушать записи. Не подтверждать автоматически.'
    else:
        step = 'Проверить существующие версии, music preview, приёмку и QC перед финалом.'
    exports = sorted((root/'exports').glob('*/QC.json'))
    return {'module': 'music', 'guide': str(BASE/'music/README_RU.md'), 'film': project['movie']['source'],
            'cues': len(cues), 'drafts': drafts, 'orders_in_current_map': states, 'assets_by_decision': Counter(assets.values()),
            'unresolved': len(missing), 'examples': sorted(missing)[:3], 'last_export_qc': str(exports[-1]) if exports else None,
            'next': step}


def status_report(path):
    header = {'ok': True, 'project': str(path), 'handoff': None, 'guide': str(BASE/'AGENTS.md')}
    try:
        root = path.resolve(strict=True)
        if root.is_file():
            if root.name.casefold() not in ('reel.json', 'project.json'):
                raise ValueError('Ожидается папка проекта, reel.json или project.json.')
            root = root.parent
        header.update(project=str(root), handoff=str(root/'HANDOFF.md') if (root/'HANDOFF.md').is_file() else None)
        montage, music = (root/'reel.json').is_file(), (root/'project.json').is_file()
        if montage == music:
            raise ValueError('Выберите отдельный проект: монтаж с reel.json или музыку с project.json (в том числе Score).')
        return {**header, **(montage_status(root) if montage else music_status(root))}
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError, AttributeError, IndexError, OverflowError, ImportError) as error:
        return {**header, 'ok': False, 'problem': str(error), 'next': 'Проверить путь и паспорт проекта. Не пересоздавать проект поверх существующего.'}
