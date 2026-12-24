"""Run the offline suite with local inputs, optionally downloading them first."""

import argparse
from pathlib import Path

from .benchmark import benchmark
from .cases import ROOT
from .materials import fetch
from .review import review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--fetch", action="store_true", help="Download missing public materials"
    )
    mode.add_argument(
        "--review", type=Path, help="Score previously labelled team workspaces"
    )
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20:
        parser.error("Choose 1 to 20 trials.")
    root = args.root.resolve()
    if args.fetch:
        fetch(root)
    summary = (
        review(args.review.resolve()) if args.review else benchmark(root, args.repeats)
    )
    for row in summary["stages"]:
        print(
            row["id"],
            "correct",
            row["correct"],
            "judged",
            row["judged"],
            "planned",
            row["planned"],
            "stable",
            row["stable"],
            "repeated",
            row["repeated"],
        )


if __name__ == "__main__":
    main()
