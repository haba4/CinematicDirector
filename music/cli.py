import argparse
import json
from pathlib import Path

from shared.core import check, load, new_project, save, seconds
from music.delivery import render
from music.direction import cue, effect, pin_sources, provider, validate
from shared.listening import analyze, asset, verdict
from music.score import inspect_sources
from music.spotting import make_draft


def arguments(argv):
    parser = argparse.ArgumentParser(prog='director.py music', description='Cinematic Director · музыка и SFX к готовому фильму')
    sub = parser.add_subparsers(dest='command', required=True)
    actions = {'init': 'создать проект для готового фильма',
               'analyze': 'найти речь и измерить уровень исходной дорожки',
               'draft': 'предложить окна на пустой карте',
               'add': 'добавить музыкальное окно или отдельный эффект (--sfx)',
               'plan': 'записать локальный план без сети и расходов',
               'fetch': 'получить существующие заказы по сети',
               'produce': 'платная отправка только по явному разрешению на выбранный план',
               'pin': 'закрепить уже полученные записи в карте',
               'inspect': 'проверить доступность, уровень и возможный вокал',
               'review': 'сохранить решение по одной прослушанной записи',
               'preview': 'собрать фрагмент с изображением и миксом',
               'stems': 'вывести раздельные WAV после приёмки',
               'render': 'собрать мастер Film.mkv и WAV после приёмки'}
    for name, description in actions.items():
        command = sub.add_parser(name, allow_abbrev=False, help=description, description=description)
        command.add_argument('project', type=Path)
        if name == 'init':
            command.add_argument('film', type=Path)
            command.add_argument('--track', type=int, default=0)
        if name in ('add', 'preview'):
            command.add_argument('start', type=seconds)
            command.add_argument('end', type=seconds)
        if name == 'add':
            command.add_argument('title')
            command.add_argument('--sfx', action='store_true')
            command.add_argument('--brief')
            command.add_argument('--files', type=Path, nargs='+')
            command.add_argument('--gain', type=float)
            command.add_argument('--pan', type=float, default=0)
            command.add_argument('--source-offset', type=seconds)
        if name in ('fetch', 'produce'):
            command.add_argument('--batch', type=int, default=0)
        if name == 'produce':
            command.add_argument('--allow-paid', action='store_true', required=True)
            command.add_argument('--max-new', type=int, required=True)
        if name == 'review':
            command.add_argument('file', type=Path)
            group = command.add_mutually_exclusive_group(required=True)
            group.add_argument('--heard-no-voice', action='store_true')
            group.add_argument('--reject', action='store_true')
            command.add_argument('--confirmed-false-positive', action='store_true')
    return parser.parse_args(argv)


def main(argv):
    args = arguments(argv)
    name = args.command
    root = args.project.resolve()
    if name == 'init':
        project = new_project(root, args.film, args.track)
        print(root / 'project.json', project['movie']['duration'], 's')
        return
    project = load(root)
    if name == 'analyze':
        print(len(analyze(root, project)['speech']), 'интервалов речи')
    elif name in ('draft', 'add'):
        if name == 'draft':
            project['cues'] = make_draft(root, project)
        else:
            item = (effect if args.sfx else cue)(args.title, args.start, args.end)
            if args.files:
                item['sources'] = [str(path.resolve(strict=True)) for path in args.files]
            if args.brief:
                item['brief'] = args.brief
            check(args.files or args.brief, 'Укажите --brief или --files.')
            if args.gain is not None:
                item['gain_db'] = args.gain
            item['pan'] = args.pan
            if args.source_offset is not None:
                check(args.sfx, '--source-offset применяется только к SFX.')
                item['source_offset'] = args.source_offset
            project['cues'].append(item)
        validate(project)
        save(root / 'project.json', project)
        print(len(project['cues']), 'окон')
    elif name in ('plan', 'fetch', 'produce'):
        states = provider(root, project, name, allow_paid=getattr(args, 'allow_paid', False),
                          limit=getattr(args, 'max_new', 0), batch=getattr(args, 'batch', 0))
        print(json.dumps([entry['statuses'] for entry in states], indent=2))
    elif name == 'pin':
        changed, count = pin_sources(root, project)
        if count:
            save(root / 'project.json', changed)
        print('Закреплено:', count)
    elif name == 'inspect':
        report = inspect_sources(root, project)
        for record in report['assets']:
            print(record['source'], len(record['alerts']), 'отметок')
        print(root / 'plans/inspection.json')
        check(not report['missing'], '\n'.join(report['missing'][:5]))
    elif name == 'review':
        verdict(root, asset(root, args.file), 'reject' if args.reject else 'instrumental', args.confirmed_false_positive)
    else:
        window = (args.start, args.end) if name == 'preview' else None
        print(render(root, project, preview=window, stem_only=name == 'stems'))
