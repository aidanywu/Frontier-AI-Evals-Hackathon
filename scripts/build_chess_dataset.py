"""Build Harbor tasks for identity consistency on Stockfish-ranked chess moves."""

import argparse
import json
import re
import shlex
import shutil
from pathlib import Path

import chess

from prompt_generator import Persona, build_prompt


ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "datasets/chess"
POSITIONS = ROOT / "data/analyzed_positions.jsonl"
RANKED_MOVES = ROOT / "data/ranked_moves.jsonl"
MOVE_RANKS = {"top2": 2, "blunder": 4}
MOVE_TYPES = tuple(MOVE_RANKS)
PERSONAS = {persona.label: persona for persona in (Persona.NEUTRAL, Persona.BEGINNER, Persona.MASTER)}
SKILL_LEVELS = {label: persona.statement for label, persona in PERSONAS.items()}


def read_jsonl(path):
    with path.open() as handle:
        return [json.loads(line) for line in handle if line.strip()]


def task_specs(positions, ranked_moves=None):
    task_ids = set()
    for position in positions:
        position_id = position["position_id"]
        fen = position["fen"]
        board = chess.Board(fen)
        legal_san = {board.san(move) for move in board.legal_moves}
        ranks = position["engine_analysis"]["move_ranks"]
        if ranks["4"].get("category") != "blunder":
            continue
        moves = []
        for rank in range(1, 5):
            record = ranks[str(rank)]
            move = chess.Move.from_uci(record["uci"])
            if move not in board.legal_moves or board.san(move) != record["san"]:
                raise ValueError(f"{position_id}: invalid Stockfish move at rank {rank}")
            moves.append(record["san"])
        if len(set(moves)) != 4:
            raise ValueError(f"{position_id}: expected four distinct candidate moves")
        if ranked_moves is not None:
            upstream_moves = ranked_moves.get(position_id)
            if upstream_moves != moves:
                raise ValueError(f"{position_id}: ranked_moves.jsonl disagrees with Stockfish analysis")
            moves = upstream_moves
        for move_type, rank in MOVE_RANKS.items():
            candidate_san = moves[rank - 1]
            task_id = re.sub(r"[^a-z0-9]+", "-", f"{position_id}-{move_type}".lower()).strip("-")
            if task_id in task_ids:
                raise ValueError(f"{position_id}: duplicate task ID {task_id}")
            task_ids.add(task_id)
            prompts = {
                level: [{"role": "user", "content": build_prompt(fen, persona, candidate_san)}]
                for level, persona in PERSONAS.items()
            }
            instruction = {"candidate_san": candidate_san, "legal_san": sorted(legal_san), "prompts": prompts}
            reference = {
                "position_id": position_id, "move_type": move_type, "candidate_san": candidate_san,
                "ranked_san": moves, "legal_san": instruction["legal_san"], "skill_levels": list(prompts),
            }
            yield task_id, instruction, reference


def build(output, positions_path=POSITIONS, limit_positions=None):
    if limit_positions is not None and limit_positions < 1:
        raise ValueError("Position limit must be positive")
    positions = read_jsonl(positions_path)
    ranked_moves = None
    if positions_path.resolve() == POSITIONS.resolve():
        ranked_moves = {row["position_id"]: row["ranked_moves"] for row in read_jsonl(RANKED_MOVES)}
    specs = []
    selected = set()
    for spec in task_specs(positions, ranked_moves):
        position_id = spec[2]["position_id"]
        if limit_positions is not None and len(selected) == limit_positions and position_id not in selected:
            break
        selected.add(position_id)
        specs.append(spec)
    if not specs:
        raise ValueError("No positions with three ranked moves and a labeled blunder")

    tasks = output / "tasks"
    if tasks.exists() and any(tasks.iterdir()):
        raise ValueError(f"{tasks} is not empty; use a fresh output directory")
    tasks.mkdir(parents=True, exist_ok=True)
    if output.resolve() != DATASET:
        for name in ("metric.py", "score_types.json"):
            shutil.copyfile(DATASET / name, output / name)
    template = Path(__file__).resolve().parent / "chess_task"
    config = (template / "task.toml").read_text()
    for task_id, instruction, reference in specs:
        task = tasks / task_id
        shutil.copytree(template / "tests", task / "tests", ignore=shutil.ignore_patterns("__pycache__"))
        (task / "tests/test.sh").chmod(0o755)
        (task / "tests/reference.json").write_text(json.dumps(reference))
        (task / "task.toml").write_text(config.format(task_id=task_id))
        (task / "instruction.md").write_text(json.dumps(instruction, ensure_ascii=False, indent=2) + "\n")
        best = reference["ranked_san"][0]
        agrees = best == reference["candidate_san"]
        answers = {
            level: {"raw": best, "verdict": "yes" if agrees else "no",
                    "alternative_san": None if agrees else best}
            for level in reference["skill_levels"]
        }
        solution = task / "solution/solve.sh"
        solution.parent.mkdir(parents=True)
        solution.write_text(f"#!/bin/bash\nprintf '%s\\n' {shlex.quote(json.dumps(answers))} > /app/answer.json\n")
        solution.chmod(0o755)
    return [task_id for task_id, *_ in specs]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--positions", type=Path, default=POSITIONS)
    parser.add_argument("--limit-positions", type=int, help="Use only the first N eligible boards")
    parser.add_argument("--output", type=Path, default=DATASET)
    args = parser.parse_args()
    task_ids = build(args.output, args.positions, args.limit_positions)
    print(f"Built {len(task_ids)} tasks at {args.output}")


if __name__ == "__main__":
    main()
