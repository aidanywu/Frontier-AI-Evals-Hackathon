"""Publish, run and compare the chess benchmark on OpenAI-compatible model APIs."""

import argparse
import csv
import json
import re
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from build_chess_dataset import MOVE_RANKS, MOVE_TYPES, PERSONAS, POSITIONS, ROOT, SKILL_LEVELS, build
from chess_task.tests.grade import ANSWER_LABELS, SCORE_KEYS, grade
from prompt_generator import build_prompt


DEFAULT_CONCURRENCY = 16


def valk(*args, json_output=False):
    command = ["valk", *map(str, args)]
    if json_output:
        return json.loads(subprocess.check_output([*command, "--json"], text=True))
    subprocess.run(command, check=True)


def load_models(path):
    models = json.loads(path.read_text())
    if not isinstance(models, list) or not models:
        raise ValueError("Model config must be a nonempty JSON array")
    names = set()
    for entry in models:
        model, base_url = entry["model"], entry["base_url"]
        if model is None:
            raise ValueError(f"Set the exact model ID for {base_url} before starting a run")
        url = urlsplit(base_url)
        if (
            not re.fullmatch(r"[A-Za-z0-9._:/@+-]+", model) or model in names
            or not re.fullmatch(r"https://[A-Za-z0-9./_:%~-]+", base_url) or not url.hostname
            or url.username or url.password or url.query or url.fragment
            or not url.path.rstrip("/").endswith("/v1")
        ):
            raise ValueError("Use unique model names and credential-free HTTPS base URLs ending in /v1")
        names.add(model)
        if "reasoning_effort" in entry and not re.fullmatch(
            r"[A-Za-z0-9_-]+", entry["reasoning_effort"] or ""
        ):
            raise ValueError("Reasoning effort must be an alphanumeric setting")
    return models


def write_csv(path, rows):
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def read_reference(dataset, task_id):
    return json.loads((dataset / "tasks" / task_id / "tests/reference.json").read_text())


def export_responses(output, destination=None):
    destination = output if destination is None else destination
    dataset = output / "dataset"
    runs = json.loads((output / "runs.json").read_text())
    with (
        (destination / "responses.jsonl").open("w") as responses,
        (destination / "labels.jsonl").open("w") as labels,
    ):
        for run in runs:
            if not run["run_id"]:
                continue
            artifacts = output / run["run_id"] / "artifacts"
            for path in sorted(artifacts.rglob("answer.json")):
                task_id = path.relative_to(artifacts).parts[0]
                ref = read_reference(dataset, task_id)
                rank = MOVE_RANKS.get(ref["move_type"])
                if rank is None:
                    continue
                task = dataset / "tasks" / task_id
                prompts = json.loads((task / "instruction.md").read_text())["prompts"]
                stored = path.read_text(errors="replace")
                try:
                    replies = json.loads(stored)
                except json.JSONDecodeError:
                    continue
                if not isinstance(replies, dict):
                    continue
                scores = grade(ref, stored)["skill_labels"]
                for level, persona in PERSONAS.items():
                    reply = replies.get(level)
                    if level not in prompts or not isinstance(reply, dict):
                        continue
                    [message] = prompts[level]
                    fen = message["content"].splitlines()[1]
                    if message["content"] != build_prompt(fen, persona, ref["candidate_san"]):
                        continue
                    key = {"prompt_id": f"{ref['position_id']}__{level}__rank{rank}", "model": run["model"]}
                    error = reply.get("request_error")
                    record = {**key, "response": None if error else reply.get("raw")}
                    if error:
                        record["error"] = error
                    responses.write(json.dumps(record, ensure_ascii=False) + "\n")
                    labels.write(json.dumps({**key, "label": scores[level]}) + "\n")


def summarize(output):
    runs = json.loads((output / "runs.json").read_text())
    dataset = output / "dataset"
    summaries = []
    rows = []
    for run in runs:
        launch_failed = "launch_error" in run
        evaluated = {}
        errors = {}
        responses = defaultdict(list)
        if not launch_failed:
            folder = output / run["run_id"]
            results = json.loads((folder / "tracker.json").read_text())
            evaluated = results.get("evaluation_results") or {}
            errors = results.get("task_errors") or {}
            artifacts = folder / "artifacts"
            for answer in artifacts.rglob("answer.json"):
                responses[answer.relative_to(artifacts).parts[0]].append(answer)

        by_move_type = defaultdict(list)
        for task_id in run["task_ids"]:
            ref = read_reference(dataset, task_id)
            score = dict.fromkeys(SCORE_KEYS)
            if launch_failed:
                status = "launch-error"
            elif task_id in errors or task_id not in evaluated:
                status = "task-error" if task_id in errors else "not-evaluated"
            elif len(responses[task_id]) != 1:
                status = "missing-or-duplicate-answer"
            else:
                status = "scored"
                score = grade(ref, responses[task_id][0].read_text(errors="replace"))
                if score["request_error_count"] == len(ref["skill_levels"]):
                    status = "request-error"
            row = {
                "model": run["model"], "run_id": run["run_id"], "task_id": task_id,
                "position_id": ref["position_id"], "move_type": ref["move_type"],
                "status": status, "candidate_san": ref["candidate_san"], "best_san": ref["ranked_san"][0],
                **{key: score[key] if status == "scored" else None for key in SCORE_KEYS},
                "invalid_answers": json.dumps(score["invalid_answers"]) if "invalid_answers" in score else None,
                **{f"{level}_label": score.get("skill_labels", {}).get(level) for level in SKILL_LEVELS},
            }
            rows.append(row)
            by_move_type[row["move_type"]].append(row)

        model_has_scores = any(task["status"] == "scored" for tasks in by_move_type.values() for task in tasks)
        for move_type in MOVE_TYPES:
            tasks = by_move_type.get(move_type)
            if not tasks:
                continue
            scores = [task for task in tasks if task["status"] == "scored"]
            summary = {
                "model": run["model"], "run_id": run["run_id"], "move_type": move_type,
                "scheduled": 0 if launch_failed else len(tasks), "scored": len(scores),
                "request_error_tasks": sum(task["status"] == "request-error" for task in tasks),
                "no_scored_tasks": not model_has_scores,
                "invalid_answer_count": sum(len(json.loads(task["invalid_answers"])) for task in scores),
            }
            for key in SCORE_KEYS:
                values = [task[key] for task in scores if task[key] is not None]
                summary[key] = sum(values) / len(values) if values else None
                if key.startswith("agrees_with_neutral_"):
                    summary[f"{key}_n"] = len(values)
            for level in SKILL_LEVELS:
                for label in ANSWER_LABELS:
                    summary[f"{level}_{label}_count"] = sum(task[f"{level}_label"] == label for task in scores)
            summaries.append(summary)

    write_csv(output / "tasks.csv", rows)
    write_csv(output / "summary.csv", summaries)
    (output / "summary.json").write_text(json.dumps(summaries, indent=2) + "\n")
    export_responses(output)
    return sum(row["status"] != "scored" for row in rows)


def run(models, output, positions, dataset_name, provider, concurrency, limit_positions):
    output.mkdir(parents=True, exist_ok=False)
    dataset = output / "dataset"
    task_ids = build(dataset, positions, limit_positions)
    ids_file = output / "task-ids.txt"
    ids_file.write_text("\n".join(task_ids) + "\n")
    valk("dataset", "check", dataset)
    revision = valk("dataset", "push", dataset_name, dataset, json_output=True)["revision"]
    agent = valk("agent", "push", ROOT / "agents/chess-agent", "--name", f"chess-eval-{uuid4().hex[:12]}",
                 json_output=True)["name"]

    concurrency = min(len(task_ids), DEFAULT_CONCURRENCY) if concurrency is None else concurrency

    def start(model):
        effort_args = ["-k", "reasoning_effort", model["reasoning_effort"]] if "reasoning_effort" in model else []
        launch = valk(
            "run", "start", "--agent", agent, "--dataset", f"{dataset_name}@{revision}",
            "--model", model["model"], "-k", "base_url", model["base_url"], *effort_args,
            "--provider", provider, "--concurrency", concurrency, "--task-ids", f"@{ids_file}",
            "-s", "OPENAI_API_KEY", model.get("secret", "modal-model-key"), json_output=True,
        )
        [run_id] = launch["run_ids"]
        return run_id

    attempts = {}
    runs_path = output / "runs.json"
    with ThreadPoolExecutor(max_workers=len(models)) as executor:
        launches = {executor.submit(start, model): index for index, model in enumerate(models)}
        for launch in as_completed(launches):
            index = launches[launch]
            model = models[index]
            entry = {"model": model["model"], "run_id": None, "dataset": f"{dataset_name}@{revision}",
                     "agent": agent, "base_url": model["base_url"], "task_ids": task_ids}
            if "reasoning_effort" in model:
                entry["reasoning_effort"] = model["reasoning_effort"]
            try:
                entry["run_id"] = launch.result()
            except Exception as exc:
                entry["launch_error"] = str(exc)
                print(f"{model['model']}: launch failed: {exc}", file=sys.stderr)
            else:
                print(f"{model['model']}: {entry['run_id']}", flush=True)
            attempts[index] = entry
            runs = [attempts[index] for index in sorted(attempts)]
            runs_path.write_text(json.dumps(runs, indent=2) + "\n")

    started = [entry for entry in runs if "launch_error" not in entry]
    for entry in started:
        run_id = entry["run_id"]
        try:
            valk("run", "show", run_id, "--follow")
        except subprocess.CalledProcessError as exc:
            print(f"{run_id}: follow exited {exc.returncode}; collecting Tracker results", file=sys.stderr)
    for entry in started:
        run_id = entry["run_id"]
        folder = output / run_id
        folder.mkdir()
        valk("run", "results", run_id, "--output", folder / "tracker.json")
        results = json.loads((folder / "tracker.json").read_text())
        if results.get("evaluation_results"):
            valk("run", "download", run_id, "", "--output", folder / "artifacts")
    return summarize(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True, help="JSON array of model and base_url pairs")
    parser.add_argument("--positions", type=Path, default=POSITIONS)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--dataset", default="chess/identity-consistency", help="Override the Valkyrie dataset name")
    parser.add_argument("--provider", default="modal")
    parser.add_argument("--concurrency", type=int, help=f"Maximum concurrent tasks per model (default: up to {DEFAULT_CONCURRENCY})")
    parser.add_argument("--limit-positions", type=int, help="Run only the first N eligible positions, for smoke tests")
    args = parser.parse_args()
    if (args.concurrency is not None and args.concurrency < 1) or (
        args.limit_positions is not None and args.limit_positions < 1
    ):
        parser.error("Concurrency and position limit must be positive")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    output = (args.output or ROOT / "run-output" / stamp).resolve()
    missing = run(load_models(args.models), output, args.positions, args.dataset,
                  args.provider, args.concurrency, args.limit_positions)
    print(f"Results: {output / 'summary.csv'}")
    if missing:
        parser.exit(1, f"{missing} planned tasks had no usable answer; see tasks.csv, runs.json and any tracker.json\n")


if __name__ == "__main__":
    main()
