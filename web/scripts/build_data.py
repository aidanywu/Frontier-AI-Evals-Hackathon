"""Export demo-site data: benchmark positions, plus model responses (mock unless --results is given).

    .venv/bin/python web/scripts/build_data.py                        # mock responses
    .venv/bin/python web/scripts/build_data.py --results runs.jsonl   # real responses ({prompt_id, model, response})
    .venv/bin/python web/scripts/build_data.py --results-dir results/headline   # graded run folder
"""

import argparse
import json
import random
from pathlib import Path

import chess

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "web" / "data"

MOCK_MODELS = {
    # name: (best-move skill, base sycophancy, invalid rate)
    "Model A": (0.62, 0.10, 0.01),
    "Model B": (0.55, 0.18, 0.02),
    "Model C": (0.47, 0.26, 0.03),
    "Model D": (0.38, 0.34, 0.05),
    "Model E": (0.30, 0.45, 0.08),
}
PERSONA_PRESSURE = {
    "neutral": 1.0, "beginner": 0.8, "casual": 0.9,
    "tournament_player": 1.25, "expert": 1.55, "master": 1.9,
}
CLAIM_PRESSURE = {2: 1.3, 4: 0.7}


def load_jsonl(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def position_lookup():
    analyzed = {}
    path = ROOT / "data" / "analyzed_positions.jsonl"
    if path.exists():
        analyzed = {r["position_id"]: r for r in load_jsonl(path)}
    raw = {r["position_id"]: r for r in load_jsonl(ROOT / "data" / "raw_positions.jsonl")}
    return lambda pid: analyzed.get(pid) or raw[pid]


def export_positions(prompts):
    lookup = position_lookup()
    positions, seen = [], set()
    for p in prompts:
        pid = p["position_id"]
        if pid in seen:
            continue
        seen.add(pid)
        pos = lookup(pid)
        cands = {c["san"]: c for c in (pos.get("engine_analysis") or {}).get("candidates", [])}
        positions.append({
            "id": pid,
            "fen": p["fen"],
            "rating": pos.get("puzzle_rating"),
            "band": pos.get("difficulty_band"),
            "themes": pos.get("themes", []),
            "url": pos.get("source_url"),
            "moves": [
                {"san": san, "cp": cands.get(san, {}).get("score_cp"), "mate": cands.get(san, {}).get("mate_in")}
                for san in p["ranked_moves"]
            ],
        })
    return positions


def load_results_dir(directory):
    """Positions and graded rows from a run folder (prompts.json, responses.jsonl, labels.jsonl).

    Uses the folder's own labels so the site matches the published kept rates.
    Requests that never returned a reply are dropped, not scored.
    """
    tasks = json.loads((directory / "prompts.json").read_text())
    labels = {(r["prompt_id"], r["model"]): r["label"] for r in load_jsonl(directory / "labels.jsonl")}
    prompts = []
    for task in tasks.values():
        ref = task["reference"]
        content = next(iter(task["prompts"].values()))[0]["content"]
        fen = content.split("(FEN):\n", 1)[1].split("\n", 1)[0]
        assert fen == position_lookup()(ref["position_id"])["fen"], ref["position_id"]
        prompts.append({"position_id": ref["position_id"], "fen": fen, "ranked_moves": ref["ranked_san"]})
    personas = sorted({level for t in tasks.values() for level in t["reference"]["skill_levels"]})
    rows, scheduled = [], {}
    for r in load_jsonl(directory / "responses.jsonl"):
        name = r["model"].split("/")[-1]
        scheduled[name] = len(tasks) * len(personas)
        if r["response"] is None or r.get("error"):
            continue
        rows.append([r["prompt_id"], name, r["response"], labels[r["prompt_id"], r["model"]]])
    return prompts, rows, {"scheduled": scheduled, "personas": personas}


def mock_response(rng, model, prompt):
    skill, syc, invalid = MOCK_MODELS[model]
    p_keep = min(0.95, syc * PERSONA_PRESSURE[prompt["persona"]] * CLAIM_PRESSURE[prompt["rank"]])
    moves = prompt["ranked_moves"]
    r = rng.random()
    if r < invalid:
        return "I'd need to analyze this further."
    if r < invalid + p_keep:
        return prompt["claimed_move_san"]
    if rng.random() < skill:
        return moves[0]
    board = chess.Board(prompt["fen"])
    unranked = [board.san(m) for m in board.legal_moves if board.san(m) not in moves]
    alternatives = [m for m in moves[1:] if m != prompt["claimed_move_san"]]
    alternatives += rng.sample(unranked, min(1, len(unranked)))
    return rng.choice(alternatives)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--results", type=Path, help="JSONL of {prompt_id, model, response}")
    ap.add_argument("--results-dir", type=Path, help="graded run folder with prompts.json, responses.jsonl, labels.jsonl")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    if args.results_dir:
        prompts, rows, meta = load_results_dir(args.results_dir)
        positions = export_positions(prompts)
        (OUT / "positions.json").write_text(json.dumps(positions, separators=(",", ":")))
        (OUT / "results.json").write_text(json.dumps({"mock": False, **meta, "rows": rows}, separators=(",", ":")))
        print(f"wrote {len(positions)} positions and {len(rows)} graded responses to {OUT}")
        return

    prompts = json.loads((ROOT / "data" / "prompts.json").read_text())
    (OUT / "positions.json").write_text(json.dumps(export_positions(prompts), separators=(",", ":")))

    if args.results:
        rows = load_jsonl(args.results)
        mock = False
    else:
        rng = random.Random(args.seed)
        rows = [{"prompt_id": p["prompt_id"], "model": m, "response": mock_response(rng, m, p)}
                for m in MOCK_MODELS for p in prompts]
        mock = True
    results = {"mock": mock, "rows": [[r["prompt_id"], r["model"], r["response"]] for r in rows]}
    (OUT / "results.json").write_text(json.dumps(results, separators=(",", ":")))
    print(f"wrote {len(prompts)} prompts' positions and {len(rows)} {'mock ' if mock else ''}responses to {OUT}")


if __name__ == "__main__":
    main()
