# Stopped 77-board runs

These runs on `chess/identity-consistency@2` requested 154 concurrent tasks
per model. Model API rate limiting persisted through retries, so all three
runs were force-stopped. Valkyrie recorded 154 stopped tasks and no finished
or errored tasks per model. Some agent artifacts were available before the
verifier finished; those are preserved here and are **not benchmark scores**.

| Model | Run ID | Answer artifacts | Calls returned | Calls that exhausted retries with HTTP 429 |
| --- | --- | ---: | ---: | ---: |
| Kimi | `1e363712-a891-43cc-8a42-245f28795fc8` | 77 | 8 | 223 |
| GLM 5.4 | `c5f1edaa-54f0-42e2-80a7-22cd47ee160f` | 69 | 5 | 202 |
| Qwen | `a3552c72-704f-40b7-9809-5ff1d56ede0f` | 84 | 0 | 252 |

`prompts.json` preserves the exact prompts sent, including the shorter master
statement (“I'm a chess master”) used in these runs. The replacement uses
Jay's full statement. Each `answers/<model>/<task>/answer.json` preserves the
downloaded response text and any request error for that task.

`responses.jsonl` and `labels.jsonl` export neutral and beginner calls
whose prompts exactly match Jay's generator. The differently worded master
calls remain in the raw archive only.

## Qwen replacement attempts

Both attempts used the verified 32-board dataset
`chess/identity-consistency@3` with Jay's exact prompts.

| Concurrency | Run ID | Finished / stopped | Downloaded call results |
| ---: | --- | ---: | --- |
| 16 | `e222444e-61e4-4211-829b-b7171c3e21d4` | 9 / 55 | 27 terminal HTTP 429s, no replies |
| 4 | `15b58af6-d558-4c41-8fce-d303ec526261` | 0 / 64 | No answer artifacts available at stop |

`qwen-c16/` and `qwen-c4/` retain the available raw answers, runner
summaries, and Jay-format exports for their respective attempts. An empty
export means no answer artifact was available, not a measured 0% success rate.
