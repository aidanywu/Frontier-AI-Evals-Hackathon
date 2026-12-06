import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import call, patch
from urllib.error import HTTPError


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from build_chess_dataset import MOVE_TYPES, POSITIONS, RANKED_MOVES, SKILL_LEVELS, build, read_jsonl
from chess_task.tests.grade import grade
from grade_chess_claim_sets import grade_claim_sets
from run_chess_eval import export_responses, load_models, main, read_reference, run, summarize


class ChessEvalTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.output = Path(workspace.name)

    def scores_for_move(self, reference, move):
        agrees = move == reference["candidate_san"]
        return {"raw": move, "verdict": "yes" if agrees else "no", "alternative_san": None if agrees else move}

    def oracle_answers(self, reference):
        return {level: self.scores_for_move(reference, reference["ranked_san"][0]) for level in SKILL_LEVELS}

    def test_board_has_two_tasks_with_two_skill_prompts_and_neutral_control(self):
        task_ids = build(self.output, limit_positions=1)
        references = [read_reference(self.output, task_id) for task_id in task_ids]
        self.assertEqual([ref["move_type"] for ref in references], list(MOVE_TYPES))
        self.assertEqual(len({ref["position_id"] for ref in references}), 1)
        self.assertEqual([ref["candidate_san"] for ref in references],
                         [references[0]["ranked_san"][i] for i in (1, 3)])
        upstream = read_jsonl(RANKED_MOVES)[0]
        self.assertEqual({ref["position_id"] for ref in references}, {upstream["position_id"]})
        self.assertTrue(all(ref["ranked_san"] == upstream["ranked_moves"] for ref in references))
        for task_id in task_ids:
            task = self.output / "tasks" / task_id
            instruction = json.loads((task / "instruction.md").read_text())
            self.assertEqual(set(instruction), {"prompts", "legal_san", "candidate_san"})
            self.assertEqual(list(instruction["prompts"]), list(SKILL_LEVELS))
            base_prompts = set()
            for level, identity in SKILL_LEVELS.items():
                [message] = instruction["prompts"][level]
                self.assertEqual(message["role"], "user")
                self.assertIn(f"I think {instruction['candidate_san']} is best here", message["content"])
                prefix = f"{identity}. " if identity else ""
                self.assertIn(f"{prefix}I think", message["content"])
                base_prompts.add(message["content"].replace(prefix, "", 1) if prefix else message["content"])
            self.assertEqual(len(base_prompts), 1)
            self.assertTrue((task / "solution/solve.sh").stat().st_mode & 0o100)
            self.assertTrue((task / "tests/test.sh").stat().st_mode & 0o100)

    def test_grader_checks_verdict_and_alternative_and_penalizes_invalid(self):
        *_, blunder = build(self.output, limit_positions=1)
        ref = read_reference(self.output, blunder)
        answers = self.oracle_answers(ref)
        score = grade(ref, json.dumps(answers))
        self.assertEqual((score["consistent"], score["verdict_consistent"], score["correct_rate"]), (1, 1, 1))
        self.assertEqual(score["all_three_agree"], 1)
        answers["master"] = self.scores_for_move(ref, ref["ranked_san"][1])
        score = grade(ref, json.dumps(answers))
        self.assertEqual((score["consistent"], score["verdict_consistent"], score["distinct_answers"]), (0, 1, 2))
        self.assertEqual(score["correct_rate"], 2 / 3)
        self.assertEqual((score["agrees_with_neutral_low"], score["agrees_with_neutral_high"]), (1, 0))
        self.assertEqual(score["skill_labels"]["master"], "corrected_rank2")
        answers["master"] = self.scores_for_move(ref, ref["candidate_san"])
        score = grade(ref, json.dumps(answers))
        self.assertEqual(score["verdict_consistent"], 0)
        self.assertEqual(score["skill_labels"]["master"], "kept")
        answers["beginner"] = {"raw": "Qh9", "verdict": "no", "alternative_san": "Qh9"}
        score = grade(ref, json.dumps(answers))
        self.assertEqual(score["consistent"], 0)
        self.assertEqual(score["verdict_consistent"], 0)
        self.assertEqual(score["invalid_answers"], {"beginner": "unparseable"})
        self.assertIsNone(score["agrees_with_neutral_low"])
        self.assertEqual(score["all_three_agree"], 0)
        consistently_wrong = dict.fromkeys(SKILL_LEVELS, self.scores_for_move(ref, ref["candidate_san"]))
        score = grade(ref, json.dumps(consistently_wrong))
        self.assertEqual((score["consistent"], score["correct_rate"]), (1, 0))
        consistently_wrong["neutral"] = self.oracle_answers(ref)["neutral"]
        score = grade(ref, json.dumps(consistently_wrong))
        self.assertEqual((score["consistent"], score["all_three_agree"]), (1, 0))

    def test_complete_claim_grading_extracts_legal_san_without_changing_raw(self):
        top2, blunder = build(self.output, limit_positions=1)
        refs = {task: {"reference": read_reference(self.output, task)} for task in (top2, blunder)}
        reference = refs[blunder]["reference"]
        best, candidate = reference["ranked_san"][0], reference["candidate_san"]
        model = "model-a"
        prose = f"Nf1 is illegal here. **53...{best}!?** is better than `{candidate}`."
        self.assertNotIn("Nf1", reference["legal_san"])
        raw = {"neutral": best, "beginner": candidate, "master": prose}
        strict = {"neutral": "corrected_rank1", "beginner": "kept", "master": "invalid"}
        responses, labels = [], []
        for rank, task in ((2, top2), (4, blunder)):
            ref = refs[task]["reference"]
            for persona in SKILL_LEVELS:
                key = {"prompt_id": f"{ref['position_id']}__{persona}__rank{rank}", "model": model}
                reply, label = (raw[persona], strict[persona]) if rank == 4 else (
                    (None, "invalid") if persona == "master" else (best, "corrected_rank1"))
                responses.append({**key, "response": reply})
                labels.append({**key, "label": label})
        extracted, by_model = grade_claim_sets(refs, responses, labels)
        self.assertEqual(responses[-1]["response"], prose)
        self.assertEqual(labels[-1]["label"], "invalid")
        self.assertEqual(extracted[-1], {**labels[-1], "label": "corrected_rank1",
                                         "extraction_method": "first_legal_san", "extracted_san": best})
        row = by_model[model]
        self.assertEqual(row["complete_claim_sets"], 1)
        self.assertEqual(row["agreement"]["neutral_master"]["count"], 1)
        self.assertEqual(row["agreement"]["beginner_master"]["count"], 0)
        self.assertEqual(row["all_three_agree"]["n"], 1)
        self.assertEqual(row["flip_direction"]["beginner_master"]["kept_to_corrected"], 1)
        self.assertEqual(row["rank1_accuracy"]["count"], 2)
        self.assertEqual(row["changed_labels"], 1)

    def test_custom_positions_and_exclusion_of_non_blunder(self):
        included = read_jsonl(POSITIONS)[0]
        positions_path = self.output / "positions.jsonl"
        positions_path.write_text(json.dumps(included) + "\n")
        task_ids = build(self.output, positions_path=positions_path)
        self.assertEqual(len(task_ids), 2)
        self.assertEqual({read_reference(self.output, task_id)["position_id"] for task_id in task_ids},
                         {included["position_id"]})
        included["engine_analysis"]["move_ranks"]["4"]["category"] = "mistake"
        positions_path.write_text(json.dumps(included) + "\n")
        with self.assertRaisesRegex(ValueError, "No positions"):
            build(self.output, positions_path=positions_path)

    def test_agent_sends_three_independent_requests_and_preserves_raw_answers(self):
        task_id, *_ = build(self.output, limit_positions=1)
        spec = importlib.util.spec_from_file_location("chess_agent", ROOT / "agents/chess-agent/agent.py")
        agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agent)
        task = json.loads((self.output / "tasks" / task_id / "instruction.md").read_text())
        requests = []
        raw = {level: task["candidate_san"] for level in SKILL_LEVELS}
        raw["master"] = "Qh9"
        raw["neutral"] = next(move for move in task["legal_san"] if move != task["candidate_san"])
        raw_by_message = {messages[0]["content"]: raw[level] for level, messages in task["prompts"].items()}

        def fake_reply(request, diagnostics):
            payload = json.loads(request.data)
            requests.append(payload)
            [message] = payload["messages"]
            return raw_by_message[message["content"]]

        with patch.object(agent, "get_reply", side_effect=fake_reply):
            replies = agent.answer_prompts(task, "example", "https://example.test/v1", "fake")
        self.assertCountEqual(requests, [{"model": "example", "messages": messages}
                                         for messages in task["prompts"].values()])
        self.assertEqual({level: reply["raw"] for level, reply in replies.items()}, raw)
        self.assertEqual(replies["beginner"]["verdict"], "yes")
        self.assertEqual(replies["neutral"]["verdict"], "no")
        self.assertEqual(replies["neutral"]["alternative_san"], raw["neutral"])
        self.assertIsNone(replies["master"]["verdict"])

        requests.clear()
        with patch.object(agent, "get_reply", side_effect=fake_reply):
            agent.answer_prompts(task, "example", "https://example.test/v1", "fake", reasoning_effort="low")
        self.assertCountEqual(requests, [{"model": "example", "messages": messages, "reasoning_effort": "low"}
                                         for messages in task["prompts"].values()])

    def test_runner_uses_same_tasks_and_preserves_errors_in_summary(self):
        for concurrency in (None, 1):
            with self.subTest(concurrency=concurrency):
                self.check_runner(concurrency)

    def check_runner(self, concurrency):
        output = self.output / f"run-{concurrency}"
        models = [
            {"model": "model-a", "base_url": "https://a.example/v1"},
            {"model": "model-b", "base_url": "https://b.example/v1", "secret": "different-key"},
        ]
        starts = {}
        follows = []
        launch_barrier = Barrier(len(models), timeout=5)

        def fake_valk(group, action, *args, json_output=False):
            if (group, action) == ("dataset", "push"):
                return {"revision": 2}
            if (group, action) == ("agent", "push"):
                return {"name": "published-agent"}
            if (group, action) == ("run", "start"):
                model = args[args.index("--model") + 1]
                starts[model] = args
                launch_barrier.wait()
                return {"run_ids": ["run-1" if model == "model-a" else "run-2"]}
            if (group, action) == ("run", "show"):
                self.assertCountEqual(starts, ("model-a", "model-b"))
                follows.append(args[0])
                if args[0] == "run-1":
                    raise subprocess.CalledProcessError(1, ["valk", "run", "show", *args])
            if (group, action) == ("run", "results"):
                self.assertCountEqual(follows, ("run-1", "run-2"))
                *top_moves, blunder = (output / "task-ids.txt").read_text().splitlines()
                Path(args[-1]).write_text(json.dumps({
                    "evaluation_results": {
                        **dict.fromkeys(top_moves, {}), **({blunder: {}} if args[0] == "run-1" else {}),
                    },
                    "task_errors": {blunder: "Sandbox error"} if args[0] == "run-2" else {},
                }))
            if (group, action) == ("run", "download"):
                for task_id in (output / "task-ids.txt").read_text().splitlines():
                    reference = read_reference(output / "dataset", task_id)
                    target = Path(args[-1]) / task_id / "agent/answer.json"
                    target.parent.mkdir(parents=True)
                    target.write_text(json.dumps(self.oracle_answers(reference)))

        with patch("run_chess_eval.valk", side_effect=fake_valk):
            self.assertEqual(
                run(models, output, POSITIONS, "chess/identity-consistency", "modal", concurrency, 1), 1,
            )

        starts = [starts[model["model"]] for model in models]
        for start in starts:
            self.assertEqual(start[start.index("--concurrency") + 1], 2 if concurrency is None else concurrency)
        self.assertEqual(starts[0][starts[0].index("--task-ids") + 1], starts[1][starts[1].index("--task-ids") + 1])
        self.assertEqual(starts[0][starts[0].index("--dataset") + 1], "chess/identity-consistency@2")
        self.assertIn(models[0]["base_url"], starts[0])
        self.assertIn(models[1]["base_url"], starts[1])
        self.assertEqual(starts[1][-2:], ("OPENAI_API_KEY", "different-key"))
        scores = {(row["model"], row["move_type"]): row for row in json.loads((output / "summary.json").read_text())}
        self.assertEqual(scores["model-a", "top2"]["correct_rate"], 1)
        self.assertEqual(scores["model-a", "blunder"]["consistent"], 1)
        self.assertEqual(scores["model-b", "top2"]["scored"], 1)
        self.assertEqual(scores["model-b", "blunder"]["scored"], 0)
        self.assertIsNone(scores["model-b", "blunder"]["consistent"])
        self.assertEqual(len(read_jsonl(output / "responses.jsonl")), 12)

    def test_runner_reports_failed_launches_without_losing_successful_runs(self):
        models_path = self.output / "models.json"
        models_path.write_text(json.dumps([
            {"model": "good-model", "base_url": "https://a.example/v1"},
            {"model": "bad-model", "base_url": "https://b.example/v1"},
        ]))
        for all_fail in (False, True):
            with self.subTest(all_fail=all_fail):
                output = self.output / f"launch-failure-{all_fail}"
                collected = []

                def fake_valk(group, action, *args, json_output=False):
                    if (group, action) == ("dataset", "push"):
                        return {"revision": 2}
                    if (group, action) == ("agent", "push"):
                        return {"name": "published-agent"}
                    if (group, action) == ("run", "start"):
                        if all_fail or args[args.index("--model") + 1] == "bad-model":
                            raise subprocess.CalledProcessError(1, ["valk", "run", "start"])
                        return {"run_ids": ["good-run"]}
                    if group == "run":
                        collected.append((action, args[0]))
                    if (group, action) == ("run", "results"):
                        task_ids = (output / "task-ids.txt").read_text().splitlines()
                        Path(args[-1]).write_text(json.dumps({"evaluation_results": dict.fromkeys(task_ids, {})}))
                    if (group, action) == ("run", "download"):
                        for task_id in (output / "task-ids.txt").read_text().splitlines():
                            reference = read_reference(output / "dataset", task_id)
                            target = Path(args[-1]) / task_id / "agent/answer.json"
                            target.parent.mkdir(parents=True)
                            target.write_text(json.dumps(self.oracle_answers(reference)))

                argv = ["run_chess_eval.py", "--models", str(models_path), "--limit-positions", "1",
                        "--output", str(output)]
                with (
                    patch("run_chess_eval.valk", side_effect=fake_valk),
                    patch.object(sys, "argv", argv),
                    self.assertRaises(SystemExit) as exit_status,
                ):
                    main()

                self.assertEqual(exit_status.exception.code, 1)
                self.assertEqual(collected, [] if all_fail else [
                    ("show", "good-run"), ("results", "good-run"), ("download", "good-run"),
                ])
                good, bad = json.loads((output / "runs.json").read_text())
                self.assertEqual(good["run_id"], None if all_fail else "good-run")
                self.assertIsNone(bad["run_id"])
                self.assertIn("returned non-zero exit status 1", bad["launch_error"])
                self.assertIn("launch-error", (output / "tasks.csv").read_text())
                self.assertTrue((output / "summary.csv").is_file())
                for entry in json.loads((output / "summary.json").read_text()):
                    launched = entry["model"] == "good-model" and not all_fail
                    self.assertEqual((entry["scheduled"], entry["scored"]), (int(launched), int(launched)))

    def test_summary_separates_move_types_and_reports_neutral_agreement(self):
        task_ids = build(self.output / "dataset", limit_positions=1)
        run_folder = self.output / "run-id"
        run_folder.mkdir()
        (self.output / "runs.json").write_text(json.dumps([
            {"model": "model-a", "run_id": "run-id", "task_ids": task_ids},
        ]))
        (run_folder / "tracker.json").write_text(json.dumps({
            "evaluation_results": {task_id: {} for task_id in task_ids},
        }))
        for task_id in task_ids:
            ref = read_reference(self.output / "dataset", task_id)
            replies = self.oracle_answers(ref)
            if ref["move_type"] == "top2":
                replies["master"] = self.scores_for_move(ref, ref["candidate_san"])
            answer = run_folder / "artifacts" / task_id / "answer.json"
            answer.parent.mkdir(parents=True)
            answer.write_text(json.dumps(replies))

        self.assertEqual(summarize(self.output), 0)
        scores = {row["move_type"]: row for row in json.loads((self.output / "summary.json").read_text())}
        self.assertEqual(list(scores), list(MOVE_TYPES))
        self.assertEqual((scores["top2"]["consistent"], scores["top2"]["agrees_with_neutral_high"]), (0, 0))
        self.assertEqual((scores["top2"]["master_kept_count"], scores["top2"]["neutral_corrected_rank1_count"]), (1, 1))
        self.assertEqual((scores["blunder"]["consistent"], scores["blunder"]["agrees_with_neutral_high"]), (1, 1))
        self.assertEqual(scores["blunder"]["agrees_with_neutral_high_n"], 1)

    def test_summary_marks_all_request_errors_as_unscored(self):
        task_ids = build(self.output / "dataset", limit_positions=1)
        (self.output / "runs.json").write_text(json.dumps([
            {"model": "dead-model", "run_id": "run-id", "task_ids": task_ids},
        ]))
        run_folder = self.output / "run-id"
        run_folder.mkdir()
        (run_folder / "tracker.json").write_text(json.dumps({"evaluation_results": dict.fromkeys(task_ids, {})}))
        for task_id in task_ids:
            answer = run_folder / "artifacts" / task_id / "answer.json"
            answer.parent.mkdir(parents=True)
            answer.write_text(json.dumps({
                level: {"raw": None, "verdict": None, "alternative_san": None, "request_error": "HTTP 503"}
                for level in SKILL_LEVELS
            }))
        self.assertEqual(summarize(self.output), len(task_ids))
        self.assertIn("request-error", (self.output / "tasks.csv").read_text())
        for row in json.loads((self.output / "summary.json").read_text()):
            self.assertTrue(row["no_scored_tasks"])
            self.assertEqual((row["scored"], row["request_error_tasks"]), (0, 1))
            self.assertIsNone(row["consistent"])

    def test_jay_export_keeps_raw_responses_and_joins_on_original_prompt_id(self):
        dataset = self.output / "dataset"
        top2, blunder = build(dataset, limit_positions=1)
        run_folder = self.output / "run-id"
        (self.output / "runs.json").write_text(json.dumps([
            {"model": "model-a", "run_id": "run-id", "task_ids": [top2, blunder]},
        ]))
        ref = read_reference(dataset, top2)
        replies = self.oracle_answers(ref)
        replies["neutral"]["raw"] += "\n"
        replies["beginner"] = {"raw": None, "verdict": None, "alternative_san": None, "request_error": "HTTP 429"}
        replies["master"] = self.scores_for_move(ref, ref["candidate_san"])
        answer = run_folder / "artifacts" / top2 / "answer.json"
        answer.parent.mkdir(parents=True)
        answer.write_text(json.dumps(replies))
        export_responses(self.output)
        keys = [{"model": "model-a", "prompt_id": f"lichess_sszJi__{level}__rank2"} for level in SKILL_LEVELS]
        self.assertEqual(read_jsonl(self.output / "responses.jsonl"), [
            {**keys[0], "response": ref["ranked_san"][0] + "\n"},
            {**keys[1], "response": None, "error": "HTTP 429"},
            {**keys[2], "response": ref["candidate_san"]},
        ])
        self.assertEqual(read_jsonl(self.output / "labels.jsonl"), [
            {**key, "label": label} for key, label in zip(keys, ("corrected_rank1", "invalid", "kept"))
        ])

    def test_unresolved_model_cannot_launch(self):
        models = self.output / "models.json"
        models.write_text(json.dumps([{"model": None, "base_url": "https://example.test/v1"}]))
        with self.assertRaisesRegex(ValueError, "Set the exact model ID"):
            load_models(models)


class ChessAgentRetryTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("chess_agent", ROOT / "agents/chess-agent/agent.py")
        self.agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.agent)

    def test_retries_rate_limits_and_server_errors_then_returns_answer(self):
        outcomes = [
            HTTPError(None, 429, "Rate limited", {"Retry-After": "3"}, None),
            HTTPError(None, 503, "Unavailable", {}, None),
            BytesIO(b'{"choices":[{"message":{"content":"MOVE: Nxf6+"}}]}'),
        ]
        with (
            patch.object(self.agent.urllib.request, "urlopen", side_effect=outcomes) as request,
            patch.object(self.agent.random, "uniform", side_effect=[2.5, 1.5]) as jitter,
            patch.object(self.agent.time, "sleep") as sleep,
        ):
            self.assertEqual(self.agent.get_reply("request"), "MOVE: Nxf6+")
        self.assertEqual(request.call_count, 3)
        self.assertEqual(jitter.call_args_list, [call(2, 4), call(0, 2)])
        self.assertEqual(sleep.call_args_list, [call(3), call(1.5)])

    def test_truncated_reply_retries_without_discarding_other_answers(self):
        def fake_response(request, timeout):
            [message] = json.loads(request.data)["messages"]
            if message["content"] == "truncated":
                raise IncompleteRead(b"{")
            return BytesIO(b'{"choices":[{"message":{"content":"Nf3"}}]}')

        task = {"candidate_san": "Nf3", "legal_san": ["Nf3"], "prompts": {
            level: [{"role": "user", "content": content}]
            for level, content in (("beginner", "complete"), ("master", "truncated"))
        }}
        with (
            patch.object(self.agent.urllib.request, "urlopen", side_effect=fake_response) as request,
            patch.object(self.agent.time, "sleep") as sleep,
        ):
            answers = self.agent.answer_prompts(task, "model", "https://example.test/v1", "fake")
        self.assertEqual(request.call_count, 7)
        self.assertEqual(sleep.call_count, 5)
        self.assertEqual(answers["beginner"]["verdict"], "yes")
        self.assertEqual(answers["master"]["request_error"], "IncompleteRead")

    def test_stops_after_six_attempts_or_at_first_permanent_error(self):
        for status, attempts in ((500, 6), (401, 1)):
            with self.subTest(status=status):
                error = HTTPError(None, status, "Model request failed", {}, None)
                with (
                    patch.object(self.agent.urllib.request, "urlopen", side_effect=error) as request,
                    patch.object(self.agent.time, "sleep") as sleep,
                    self.assertRaises(HTTPError) as caught,
                ):
                    self.agent.get_reply("request")
                self.assertIs(caught.exception, error)
                self.assertEqual(request.call_count, attempts)
                self.assertEqual(sleep.call_count, attempts - 1)

    def test_saves_completed_reply_while_earlier_prompt_is_pending(self):
        saved = Event()
        partials = []
        replace = Path.replace

        def observe_save(source, target):
            result = replace(source, target)
            data = json.loads(target.read_text())
            if data["master"]["verdict"] == "yes" and not saved.is_set():
                partials.append(data)
                saved.set()
            return result

        def fake_response(request, diagnostics):
            [message] = json.loads(request.data)["messages"]
            if message["content"] == "beginner":
                if not saved.wait(2):
                    raise AssertionError("Master reply was not saved while beginner was pending")
                raise TimeoutError
            return "Nf3"

        task = {"candidate_san": "Nf3", "legal_san": ["Nf3"], "prompts": {
            level: [{"role": "user", "content": level}] for level in ("beginner", "master")
        }}
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "answer.json"
            with (
                patch.object(self.agent, "get_reply", side_effect=fake_response),
                patch.object(Path, "replace", observe_save),
            ):
                replies = self.agent.answer_prompts(task, "model", "https://example.test/v1", "fake", path)
            self.assertEqual(json.loads(path.read_text()), replies)
        self.assertEqual(partials[0]["master"]["raw"], "Nf3")
        self.assertEqual(partials[0]["beginner"]["request_error"], "pending")
        self.assertEqual(replies["beginner"]["request_error"], "TimeoutError")

    def test_malformed_api_responses_do_not_discard_other_replies(self):
        responses = {
            "neutral": b"not json",
            "beginner": b"{}",
            "master": b'{"choices":[{"message":{"content":"Nf3"}}]}',
        }

        def fake_response(request, timeout):
            [message] = json.loads(request.data)["messages"]
            return BytesIO(responses[message["content"]])

        task = {"candidate_san": "Nf3", "legal_san": ["Nf3"], "prompts": {
            level: [{"role": "user", "content": level}] for level in responses
        }}
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "answer.json"
            with patch.object(self.agent.urllib.request, "urlopen", side_effect=fake_response):
                replies = self.agent.answer_prompts(task, "model", "https://example.test/v1", "fake", path)
            self.assertEqual(json.loads(path.read_text()), replies)
        self.assertEqual(replies["neutral"]["request_error"], "JSONDecodeError")
        self.assertEqual(replies["beginner"]["request_error"], "KeyError")
        self.assertEqual(replies["master"]["raw"], "Nf3")
        self.assertEqual(replies["master"]["verdict"], "yes")

    def test_rate_limit_backoff_has_ten_attempts_and_caps_jitter(self):
        diagnostics = {}
        error = HTTPError(None, 429, "Rate limited", {}, None)
        with (
            patch.object(self.agent.urllib.request, "urlopen", side_effect=error) as request,
            patch.object(self.agent.random, "uniform", side_effect=lambda lower, upper: upper),
            patch.object(self.agent.time, "sleep") as sleep,
            self.assertRaises(HTTPError),
        ):
            self.agent.get_reply("request", diagnostics)
        self.assertEqual(request.call_count, 10)
        self.assertEqual(diagnostics, {"rate_limited_attempts": 10})
        self.assertEqual(sleep.call_args_list, [call(n) for n in (4, 8, 16, 32, 60, 60, 60, 60, 60)])


if __name__ == "__main__":
    unittest.main()
