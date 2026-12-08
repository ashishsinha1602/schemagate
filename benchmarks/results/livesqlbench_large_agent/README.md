# LiveSQLBench-Large-v1: schemagate + a Claude Code agent (Claude Opus 5.5)

**40.21% (193 of 480 tasks)**, scored with LiveSQLBench's own evaluator (`evaluation.py`, PostgreSQL, multi-thread):

| | |
|---|---|
| Instances | 480 |
| Passed | 193 |
| Execution errors | 3 |
| Timeouts | 0 |
| **Overall accuracy** | **40.21%** |

`report.txt` is the evaluator's full output, one line per task.

## How it works

schemagate picks the tables and External Knowledge entries for each question, instead of sending the whole
schema (about 1,000 columns per database). A Claude Code agent with Claude Opus 5.5 then writes the SQL and can
test it on the task's database. Every call is rolled back.

No gold SQL or test cases are shown to the agent. Those fields are only used by the evaluator.

## Cost

The run used a Claude Max subscription. At Anthropic list prices, Claude Code reported **$937.19 in total, $1.95 per task** (average 4.2 agent turns per task).

## Files

- `predictions.jsonl`: `instance_id`, `selected_database`, `pred_sqls` for all 480 tasks. No gold fields.
- `report.txt`: the official evaluator output.
- The agent runner is not included in this folder.

## What this run did not record

Only the final SQL of each task was kept, not the agent's SQL calls on the way there. So this run cannot say how often the first query errored, how many executions a task took, or whether the final answer was tested before it was given. The runner has recorded this since 2026-12-01; no such numbers exist for the 40.21% run.

## Check the score

Set up LiveSQLBench-Large-v1 locally (the `livesqlbench_postgresql_large_v1` Docker database and the task file with External Knowledge from the BIRD team), then score the predictions in this folder:

```
python evaluation.py --jsonl_file predictions.jsonl --db_host livesqlbench_postgresql_large_v1 --db_port 5432 --output_dir <dir>/eval
```
