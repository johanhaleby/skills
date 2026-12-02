#!/usr/bin/env python3
"""Check an event model against the rules R1 to R14 in references/event-model.md."""
import argparse
import sys
from pathlib import Path

import model

EPILOG = """\
Prints one finding per line, every finding in one run, each ending in the fix and the rule:
  <file>: line <n>, <where>: <problem>. <fix>. [R<k>]
or, for a valid model, with the slices and lanes of the whole file, every flow counted:
  ok: <file>: <N> slices, <L> lanes

Story steps (`step: {board, n}`) are looked up among *.story.json in --stories, by default
the directory holding MODEL. With --steps FILE they are looked up in that file instead, a JSON list
  [{"title": ..., "key": ..., "sentences": [{"n": 1, "text": ...}]}]
which the workshop tool exports, and no story files and no domain-storytelling skill are
needed. Rule R10 then reads the titles, sentence numbers and texts from the list, reports two
entries with one title when a slice names it, and wants a `step` on every slice. --steps and
--stories cannot be combined.

PyYAML is needed. Without it here, the script relaunches once through
scripts/run_with_yaml.py, which tries EVENT_MODEL_PYTHON first.

exit codes:
  0  valid
  1  findings, or a bad command line
  2  MODEL or the --steps file cannot be read, no interpreter has PyYAML, or the domain-storytelling
     checkout is missing (not needed with --steps)
"""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        sys.exit(1)


STEPS_HELP = ("JSON file of the workshop's stories, [{\"title\", \"key\", \"sentences\": [{\"n\", \"text\"}]}], "
              "read in place of the *.story.json files. Every slice must then carry a `step`")


def add_steps_argument(parser):
    parser.add_argument("--steps", metavar="FILE", help=STEPS_HELP)


def steps_from(parser, args):
    """The Steps of --steps, None without it. --stories and --steps name two sources, so both is a bad command line.
    Raises model.Unreadable."""
    if args.steps is not None and args.stories:
        parser.error("--steps and --stories both name where the stories are, pass one")
    return model.read_steps(args.steps) if args.steps is not None else None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = Parser(prog="validate.py", description=__doc__.strip(), epilog=EPILOG,
                    formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("model", metavar="MODEL", help="the .eventmodel.yml file to check")
    parser.add_argument("--stories", metavar="DIR", help="directory holding the linked *.story.json files")
    add_steps_argument(parser)
    args = parser.parse_args(argv)
    model.ensure_yaml(__file__, argv)

    path = Path(args.model)
    try:
        steps = steps_from(parser, args)
        data, findings = model.check(path, Path(args.stories) if args.stories else None, steps)
    except model.Unreadable as error:
        print(error, file=sys.stderr)
        return 2
    if findings:
        for finding in findings:
            print(finding.format(args.model))
        return 1
    parsed = model.Model(data)
    print(f"ok: {args.model}: {len(parsed.slices)} slices, {len(parsed.lanes())} lanes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
