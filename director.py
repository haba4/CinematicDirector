import argparse
import json
import sys
from pathlib import Path


def main(argv):
    if not argv or argv in (['music'], ['montage']):
        from music.studio import launch
        launch(montage=argv == ['montage'])
        return 0
    if argv[0] in ('-h', '--help', 'doctor', 'status'):
        parser = argparse.ArgumentParser(prog='director.py', description='Cinematic Director · без аргументов открывается студия.',
                                         epilog='Первый запуск Astra: AGENTS.md → doctor → status ПАПКА. Справка раздела: montage --help или music --help.')
        commands = parser.add_subparsers(dest='command', required=True)
        commands.add_parser('doctor', help='локальная проверка установки, без сети и заказов')
        status = commands.add_parser('status', help='прочитать состояние проекта и подсказать следующий шаг')
        status.add_argument('project', type=Path)
        commands.add_parser('montage', help='монтаж роликов → Picture.mkv и проект Score')
        commands.add_parser('music', help='партитура и эффекты → WAV и Film.mkv')
        args = parser.parse_args(argv)
        from shared.assistant import doctor, status_report
        report = doctor() if args.command == 'doctor' else status_report(args.project)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report['ok'] else 1
    if argv[0] == 'montage':
        from montage.edit import main as assemble
        assemble(argv[1:])
    else:
        from music.cli import main as score
        score(argv[1:] if argv[0] == 'music' else argv)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (ValueError, OSError, KeyError, TypeError, ImportError, ZeroDivisionError) as error:
        print(f'Ошибка: {error}', file=sys.stderr)
        sys.exit(1)
