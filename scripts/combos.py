#!/usr/bin/env python3
"""Check the combos repository and compute combo ids.

  combos.py validate --root DIR
  combos.py id --spec FILE
  combos.py changed-aliases --root DIR --before SHA --after SHA
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bpc import combos  # noqa: E402
from bpc.spec import combo_id  # noqa: E402


def cmd_validate(args):
    errors = combos.validate(args.root)
    for message in errors:
        print(message, file=sys.stderr)
    if errors:
        return 1
    specs, aliases = combos.load(args.root)
    print(f"{len(specs)} combos, {len(aliases)} aliases")
    return 0


def cmd_id(args):
    try:
        text = sys.stdin.read() if args.spec == "-" else Path(args.spec).read_text(encoding="utf-8")
        raw = json.loads(text)
        if isinstance(raw, dict):
            raw = {key: value for key, value in raw.items() if key != "targets"}
        print(combo_id(raw))
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_changed_aliases(args):
    try:
        names = combos.changed_aliases(args.root, args.before, args.after)
    except combos.CombosError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    for name in names:
        print(name)
    return 0


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate", help="check every spec and alias file")
    validate.add_argument("--root", required=True, help="combos repository checkout")
    validate.set_defaults(run=cmd_validate)

    ident = commands.add_parser("id", help="print the combo id of a spec")
    ident.add_argument("--spec", required=True, help="spec JSON file, or - for stdin")
    ident.set_defaults(run=cmd_id)

    changed = commands.add_parser("changed-aliases",
                                  help="print the aliases added or modified between two commits")
    changed.add_argument("--root", required=True, help="combos repository checkout")
    changed.add_argument("--before", required=True, help="commit before the push")
    changed.add_argument("--after", required=True, help="commit after the push")
    changed.set_defaults(run=cmd_changed_aliases)

    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
