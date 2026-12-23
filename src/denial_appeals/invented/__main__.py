"""`python -m denial_appeals.invented`: make an invented clinic, or load its records.

--claims N --out DIR [--seed S] [--day YYYY-MM-DD]   write the files into a new folder
--load DIR/fhir --to URL                             send the bundles to a test record system
"""

import argparse
import sys
from datetime import date

from denial_appeals.invented import clinic, load


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m denial_appeals.invented")
    parser.add_argument("--claims", type=int, help="how many claims to invent")
    parser.add_argument("--out", help="a new or empty folder to write")
    parser.add_argument("--seed", type=int, default=1, help="the same seed gives the same files")
    parser.add_argument(
        "--day",
        type=date.fromisoformat,
        default=clinic.BASE_DAY,
        help="the day the clinic is set on, YYYY-MM-DD; use today's date to see fresh deadlines",
    )
    parser.add_argument("--load", help="the folder of bundles, DIR/fhir")
    parser.add_argument("--to", help="the test record system's address")
    args = parser.parse_args(argv)
    making = args.claims is not None or args.out is not None
    loading = args.load is not None or args.to is not None
    if making == loading:
        parser.error("give --claims and --out, or --load and --to")
    try:
        if making:
            if args.claims is None or args.out is None:
                parser.error("--claims and --out go together")
            files = clinic.write_clinic(args.out, args.claims, args.seed, args.day)
            print(f"Wrote {args.claims} invented claims in {files} files to {args.out}.")
        else:
            if args.load is None or args.to is None:
                parser.error("--load and --to go together")
            bundles, entries = load.load(args.load, args.to, say=lambda t: print(t, flush=True))
            print(f"Loaded {bundles} bundles ({entries} records) into the test record system.")
    except (clinic.Refused, load.LoadRefused) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
