# BIRD Mini-Dev (2026 update): one agent, three databases + Claude Opus 5.5

Scores are from Mini-Dev's own `evaluation/evaluation_ex.py` (strict EX), run on the prediction files in this folder.
The `*.ex.txt` files are its output. This is a new run; our first entry, from November, is in
[`../bird_minidev_2026/`](../bird_minidev_2026/).

## Results (EX, all 500 questions per database)

| Setup | SQLite | MySQL | PostgreSQL | Overall |
|---|---|---|---|---|
| **One agent, three databases + Claude Opus 5.5** | **94.20** | **90.00** | **93.60** | **92.60** |
| KORD bundle + inspect mode + Claude Opus 5.5 (BIRD's board) | 93.00 | 87.00 | 88.80 | 89.60 |
| Execution-guided repair + Claude Opus 5.5 (our November entry) | 93.40 | 86.20 | 87.80 | 89.13 |
| Claude Opus 5.5 (BIRD's board) | 90.00 | 84.40 | 87.00 | 87.13 |

The other rows are as listed on BIRD's board on 2026-12-08.

By difficulty (simple / moderate / challenging; 8 / 32 / 460 questions): SQLite 87.50 / 96.88 / 94.13,
MySQL 87.50 / 93.75 / 89.78, PostgreSQL 87.50 / 96.88 / 93.48.

## What was run

Mini-Dev asks the same 500 questions on all three databases. One Claude Opus 5.5 agent (high effort) handles each question and
writes the three queries together:

1. The agent gets BIRD's schema text for the three databases, the question with its notes, and BIRD's two rules about returning
   exactly what is asked.
2. It has one tool, which runs read-only SQL on the three databases and shows whether the three results are the same.
   It looks at the data first, then writes the queries and compares their results.
3. After the run, every query was run again without the gold SQL. The three results differed on 6 questions. Each got one
   retry, and the retry always replaced the first answer. One of the 6 changed.

The agent never sees the gold SQL. There is one model, one answer per question, no voting, no fine-tuning and no training examples.

## Notes

- **Joint answers:** the three queries for a question come from the same agent, so the three scores are not independent runs.
- **Scored once:** the method was fixed before scoring, and the new predictions were scored once.
- **Evaluator check:** before that, we scored our November files again with the same setup. SQLite and PostgreSQL gave the listed
  scores. MySQL gave 86.40 instead of 86.20, a difference of one question.
- **schemagate's table selection was not used.** These databases are small enough to show the agent the whole schema.
- **Code:** the runner is not published. The predictions are complete, so the scores can be checked with BIRD's evaluator.

## Check the scores

- Data: `birdsql/bird_mini_dev` on Hugging Face, with the databases from Mini-Dev's `dev_databases`. We used MySQL 8.4 and
  PostgreSQL 16, loaded with Mini-Dev's dumps.
- Run `evaluation_ex.py --sql_dialect SQLite|MySQL|PostgreSQL` with the gold SQL from `data/`, one line per question in
  `question_id` order (`<SQL>\t<db_id>`), and `--meta_time_out 60`.
