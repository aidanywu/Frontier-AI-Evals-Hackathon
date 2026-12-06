"""Look up a move's saved rank for a chess position (1–4, or 5 if unlisted)."""

import argparse
import json
from pathlib import Path


DEFAULT_INPUT = Path(__file__).resolve().parents[1] / "data" / "ranked_moves.jsonl"


def load_rankings(path=DEFAULT_INPUT):
    """Load position IDs and their four SAN moves, rejecting ambiguous data."""
    rankings = {}
    with Path(path).open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError("expected an object")
                position_id = record.get("position_id")
                moves = record.get("ranked_moves")
                if not isinstance(position_id, str) or not position_id.strip():
                    raise ValueError("expected a nonempty position_id")
                if position_id in rankings:
                    raise ValueError(f"duplicate position_id: {position_id}")
                if (
                    not isinstance(moves, list)
                    or len(moves) != 4
                    or any(not isinstance(move, str) or not move.strip() for move in moves)
                ):
                    raise ValueError("expected four nonempty move strings")
                move_ranks = {move.strip(): rank for rank, move in enumerate(moves, 1)}
                if len(move_ranks) != 4:
                    raise ValueError("ranked moves must be distinct")
                rankings[position_id] = move_ranks
            except ValueError as exc:
                raise ValueError(f"{path}:{line_number}: {exc}") from exc
    return rankings


def evaluate_move(position_id, move, rankings=None):
    """Return the saved SAN move rank, or 5 for a move absent from this position.

    Matching is case-sensitive and ignores surrounding whitespace only.
    Unknown position IDs raise ValueError. Rank 5 does not imply a legal move.
    Pass load_rankings() once when evaluating many moves to avoid repeated reads.
    """
    if rankings is None:
        rankings = load_rankings()
    if position_id not in rankings:
        raise ValueError(f"Unknown position ID: {position_id}")
    return rankings[position_id].get(move.strip(), 5)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("position_id", help="Position ID, such as lichess_sszJi")
    parser.add_argument("move", help="SAN move, such as Nxf6+ (case-sensitive)")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Ranked-move JSONL file")
    args = parser.parse_args(argv)
    try:
        rank = evaluate_move(args.position_id, args.move, load_rankings(args.input))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(rank)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
