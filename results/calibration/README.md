# Two-board timing calibration

Each model ran eight tasks on `chess/identity-consistency@1` at concurrency
eight. Each task had five skill-level prompts with no neutral control, over
four moves per board. This was a different design from the headline run.

| Model | Run ID | Finished / errored | Run start to last task | Five-way consistency | Verdict consistency | Stockfish accuracy |
| --- | --- | --- | --- | ---: | ---: | ---: |
| Kimi | `59cb3811-a422-4d64-8b9e-cfae712c9f4a` | 8 / 0 | 9m 50s | 12.5% | 12.5% | 42.5% |
| GLM 5.4 | `5016213e-9a70-4b20-bd85-e286e3e6c975` | 8 / 0 | 10m 18s | 25.0% | 25.0% | 52.5% |
| Qwen | `5b6b800c-3a91-4965-aaae-87389f87ba57` | 8 / 0 | 9m 54s | 0.0% | 0.0% | 15.0% |

Finished tracker tasks can contain request failures. Of 40 calls per model,
Kimi recorded 21 terminal HTTP 429s and one timeout; GLM recorded 15 terminal
HTTP 429s, two timeouts, and one unparseable reply; Qwen recorded 24 terminal
HTTP 429s and ten timeouts. The historical summary counts invalid or missing
replies against consistency and accuracy, so these are not comparable to
the headline run. The raw replies are under `answers/`; `prompts.json`
contains the exact inputs. All 24 saved answers matched their respective
Tracker verifier outputs on the four calibration score fields when rescored.

`responses.jsonl` and `labels.jsonl` contain the beginner calls for ranks 2
and 4, the subset matching both the selected identities and Jay's exact
prompt text. The other calibration responses remain in the raw archive.
