import argparse
import json
from pathlib import Path
import sys
from .access import ProfileError, load
from .batch import run
from .plan import Invalid
from .transport import ApiError, Transport


def main():
    parser = argparse.ArgumentParser(prog='Lumean', allow_abbrev=False)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('preflight')
    commands.add_parser('check')
    for action in ('plan','status','submit','fetch','produce'):
        command = commands.add_parser(action, allow_abbrev=False)
        command.add_argument('manifest', type=Path)
        if action in ('submit','produce'):
            command.add_argument('--allow-paid', action='store_true')
        if action in ('submit','fetch','produce'):
            command.add_argument('--workers', type=int, default=3)
        if action in ('fetch','produce'):
            command.add_argument('--wait', type=int, default=120)
    args = parser.parse_args()
    if args.action == 'preflight':
        load()
        print('Lumean: Windows profile OK')
        return 0
    if args.action == 'check':
        result = Transport(load()).check()
        print(json.dumps(result))
        return int(not result['active'])
    client = Transport(load()) if args.action in ('submit','fetch','produce') else None
    result = run(args.action, args.manifest, client, allow_paid=getattr(args,'allow_paid',False),
                 workers=getattr(args,'workers',3), wait=getattr(args,'wait',120))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    allowed = {'COMPLETE'}
    if args.action in ('plan','status'):
        allowed.update(('NEW','ACCEPTED'))
    if args.action == 'submit':
        allowed.add('ACCEPTED')
    return int(not set(result['statuses'].values()) <= allowed)


def cli():
    try:
        return main()
    except (Invalid, ApiError, ProfileError) as error:
        print(type(error).__name__, error, file=sys.stderr)
        return 2
    except Exception as error:
        print(type(error).__name__, 'Check profile, manifest and film-local journal.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(cli())
