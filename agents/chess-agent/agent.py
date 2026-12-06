"""Query each skill level in a separate model conversation."""

import argparse
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.client import IncompleteRead
from pathlib import Path


MAX_ATTEMPTS = 6
RATE_LIMIT_ATTEMPTS = 10
RATE_LIMIT_BACKOFF_CAP = 60


def normalize_san(text):
    return text.strip().strip("`").rstrip("+#").replace("0", "O")


def get_reply(request, diagnostics=None):
    for attempt in range(RATE_LIMIT_ATTEMPTS):
        try:
            with urllib.request.urlopen(request, timeout=540) as response:
                return json.load(response)["choices"][0]["message"]["content"] or ""
        except (urllib.error.HTTPError, IncompleteRead) as exc:
            rate_limited = isinstance(exc, urllib.error.HTTPError) and exc.code == 429
            if rate_limited and diagnostics is not None:
                diagnostics["rate_limited_attempts"] = diagnostics.get("rate_limited_attempts", 0) + 1
            max_attempts = RATE_LIMIT_ATTEMPTS if rate_limited else MAX_ATTEMPTS
            if attempt >= max_attempts - 1:
                raise
            retry_after = ""
            if isinstance(exc, urllib.error.HTTPError):
                if exc.code != 429 and not 500 <= exc.code < 600:
                    raise
                retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
                exc.close()
            if rate_limited:
                ceiling = min(RATE_LIMIT_BACKOFF_CAP, 2**(attempt + 2))
                delay = random.uniform(ceiling / 2, ceiling)
            else:
                delay = random.uniform(0, 2**attempt)
            if retry_after.isascii() and retry_after.isdecimal():
                delay = max(delay, int(retry_after))
            time.sleep(delay)


def answer_prompts(task, model, base_url, api_key, answer_path=None, *, reasoning_effort=None):
    legal = {normalize_san(san): san for san in task["legal_san"]}
    candidate = task["candidate_san"]

    def answer(messages):
        payload = {"model": model, "messages": messages}
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        request = urllib.request.Request(
            base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        )
        diagnostics = {}
        try:
            raw = get_reply(request, diagnostics)
        except (urllib.error.URLError, TimeoutError, IncompleteRead) as exc:
            error = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            return {"raw": None, "verdict": None, "alternative_san": None, "request_error": error, **diagnostics}
        move = legal.get(normalize_san(raw)) if isinstance(raw, str) else None
        if move is None:
            return {"raw": raw, "verdict": None, "alternative_san": None, **diagnostics}
        agrees = move == candidate
        return {"raw": raw, "verdict": "yes" if agrees else "no", "alternative_san": None if agrees else move,
                **diagnostics}

    prompts = task["prompts"]
    replies = {level: {"raw": None, "verdict": None, "alternative_san": None, "request_error": "pending"}
               for level in prompts}

    def save():
        if answer_path is not None:
            pending_path = answer_path.with_name(f"{answer_path.name}.tmp")
            pending_path.write_text(json.dumps(replies))
            pending_path.replace(answer_path)

    save()
    with ThreadPoolExecutor(max_workers=len(prompts)) as executor:
        requests = {executor.submit(answer, messages): level for level, messages in prompts.items()}
        for request in as_completed(requests):
            level = requests[request]
            try:
                replies[level] = request.result()
            except Exception as exc:
                replies[level]["request_error"] = type(exc).__name__
            save()
    return replies


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("prompt_path")
    parser.add_argument("answer_path")
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--reasoning-effort")
    args = parser.parse_args()

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        sys.exit("OPENAI_API_KEY is not set")

    task = json.loads(Path(args.prompt_path).read_text())
    answer_prompts(task, args.model, args.base_url, api_key, Path(args.answer_path),
                   reasoning_effort=args.reasoning_effort)


if __name__ == "__main__":
    main()
