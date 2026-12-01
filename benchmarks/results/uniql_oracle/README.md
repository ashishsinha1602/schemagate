# UniQL, Oracle dialect: schemagate end to end, scored by UniQL's own evaluator

[UniQL](https://github.com/JerryGao818/UniQL) translates BIRD dev's 1,534 questions into 16 SQL dialects.
Its Oracle data is BIRD's 11 dev databases, loaded by its own `migration/oracle/insert_to_oracle.py`. The
score is execution accuracy from its `evaluation/evaluate.py --dialect oracle`.

The run is the `uniql-oracle` GitHub Actions workflow (run 39340551822, 2026-10-19). It uses Oracle Free
23ai in a container, UniQL at e69c6b3, and Gemini 2.5 Flash on OCI Generative AI.

## Re-run on UniQL's 2026-11-12 release

UniQL's 2026-11-12 release (dec96c9, "dev-gold-audit-20261112") re-audited the Oracle gold. The gold now
quotes the original table and column names, so `"frpm"` and `FRPM` are different tables. The release also
ships a new loader that checks every source database's SHA-256 and reads every table back, and a new
evaluator that scores in a fixed session (`NLS_DATE_FORMAT='YYYY-MM-DD'` and five more).
GitHub Actions run 43499524319, 2026-11-13:

| Gemini 3.8 Flash, Gemini API, 1,534 questions | simple (925) | moderate (464) | challenging (145) | total |
|---|---|---|---|---|
| **with execution repair** (UniQL's evaluator, `gemini-3.8-flash_oracle_20261112.evaluator.txt`) | 69.84 | 57.76 | 56.55 | **64.93** (996) |
| first try only (from the per-question log) | | | | 63.69 (977) |

- **The model is not the one in the rows below.** Google's Gemini API no longer serves Gemini 2.5 Flash to
  new keys, and the OCI signing key used for the earlier runs is gone. So this run is Gemini 3.8 Flash, and
  64.93 is not a like-for-like comparison with 64.47.
- **Repair hardly matters any more.** 1,496 first queries ran without an error. 38 needed one repair, and 19
  of those ended correct.
- **8 questions got no SQL.** Gemini returned 503 or 502 for questions 270, 285, 287, 309, 310, 325, 339
  and 657. They are scored wrong. The runner now retries those errors. If all 8 were right, the total would
  be 65.45.
- **The setup checked out before the model was called:**
  - every table of the 11 databases passed the loader's readback check;
  - all 1,534 gold queries executed and returned rows;
  - the dry run (gold SQL as the prediction) scored 100.00 (run 43492079967);
  - no question was refused a connection.

**What it took to run UniQL's release:**
- **BIRD's official `dev.zip`** (dev_20240627) for the databases. The minidev copies fail the loader's
  SHA-256 check.
- **python-oracledb 3.4.2.** On 26.x (thin mode), the loader failed on `posts.Body` with ORA-01461, and
  `postHistory` read back a different fingerprint on every run.
- **`processes=1000` on Oracle Free.** The evaluator opens fresh connections per question, and with the
  image's default the listener refused 170 of 1,534 in a dry run (ORA-12516).
  `benchmarks/uniql_oracle_rescore.py` re-scores any question that was refused, with UniQL's own evaluator.
  It had nothing to do in this run.
- **The runner checks queries in the evaluator's session** (`UNIQL_SESSION`). Otherwise, 81 date
  comparisons that are correct there fail with ORA-01843 and get "repaired".
- **schemagate quotes case-sensitive Oracle names** as reflected (#229). A table stored as `frpm` is shown to
  the model as `"frpm"`, not `frpm`, which Oracle reads as `FRPM`.

Files:
- `gemini-3.8-flash_oracle_20261112.json`: the predictions as given to the evaluator.
- `gemini-3.8-flash_oracle_20261112.log.jsonl`: per question, the tables selected, any errors and repairs,
  and the final SQL.
- `gemini-3.8-flash_oracle_20261112.verdicts.json`: the evaluator's verdict per question.

## Result

| | Oracle EX (1,534 questions) |
|---|---|
| **schemagate + Gemini 2.5 Flash, with Oracle rules, first try only** | **64.47** (989) |
| schemagate + Gemini 2.5 Flash, with Oracle rules, with execution repair | 67.60 (1,037) |
| UniQL's best published Oracle baseline (Claude Sonnet 4.5, single try) | 49.61 |
| UniQL baseline, DeepSeek-v4-flash | 43.22 |
| UniQL baseline, Gemini 2.5 Pro | 26.14 |

The re-run is GitHub Actions run 39352742210, on the code merged in #161. **On the first try, which is
like-for-like with the published single-try baselines, schemagate with a light model is 14.9 points above
the best published model.** The leaderboard submission is
`uniql_submission_oracle_gemini-2.5-flash.zip`: `metadata.json` plus the evaluator's per-question output.

### Before and after the Oracle rules

| Same model, same 1,534 questions | First try | With repair | First tries that needed repair |
|---|---|---|---|
| Before (run 39340551822) | 35.01 | 69.88 | 694 |
| After: Oracle rules in the prompt (#161) | **64.47** | 67.60 | 85 |

In the first run, two mistakes made up 651 of the 694 failed first queries:
- `FROM t AS x`: Oracle does not allow AS before a table alias (ORA-03048, 551 queries);
- a bare reserved word such as `DATE` or `NUMBER` used as a column name (ORA-03050, 100 queries).

schemagate now gives the model Oracle's rules when the target is Oracle (`DIALECT_RULES` in `answer.py`). The
repaired score moves within run-to-run noise. Nearly every first query now runs, so the repair step matters
much less.

**No held-out set.** The two rules were read from the error log of these 1,534 questions, and the re-run is
the same 1,534 questions. The rules are about Oracle syntax (no `AS` before a table alias; quote reserved
words used as column names), not about any question's content, but 64.47 is still a number measured on the
set the rules came from. There is no second Oracle question set to report yet. The two rules were also added
together, so their separate contributions are only known from the first run's error counts: 551 of the 694
failed first tries were ORA-03048 and 100 were ORA-03050.

**About the first run (before the rules): its rows were measured differently, so read them with that in
mind.** UniQL's published baselines are
models answering once, with no execution feedback. schemagate is a system: it runs the query, and if Oracle
raises an error, the model sees the error and fixes the query, up to 3 times.
- On Oracle, 694 of 1,534 first attempts raised an error, mostly from quoted upper-case identifiers and
  Oracle-specific syntax.
- 535 of those were fixed into correct answers.
- The "first try only" row is exact, not estimated. It counts the questions answered correctly with no
  repair, because a query that errors scores zero.

So:
- **With repair,** schemagate on a light model is 20 points above the best published model.
- **On a first try,** it is below the bare models.

The repair loop is the difference. Teaching schemagate's prompt Oracle's quoting and syntax should raise the
first-try number.

## What runs, per question

`benchmarks/uniql_oracle.py`:
1. schemagate reflects that database's Oracle user, with sampled values for short text columns.
2. It selects the tables the question needs (top 8).
3. The prompt gets their DDL plus BIRD's column descriptions for those tables, and the question with its
   evidence hint.
4. The model writes one Oracle query.
5. A database error goes back to the model, up to 3 times.
6. If the model declines (22 times), it is asked once for its best reading.

The gold SQL is never shown to the model. The runner copies it into the output file only because UniQL's
evaluator reads it from there.

## Checks before the paid run

All of these ran free on GitHub Actions:
- Every gold query was executed: 1,530 of 1,534 run. Four fail with `ORA-01791` (questions 514, 1123, 1125,
  1263). That is UniQL's data, and it affects every entry equally.
- A dry run put the gold SQL through the runner and the evaluator as the prediction, and scored 100.00.

## Notes

- **UniQL's users look like Oracle's own.** UniQL's loader creates each user with `_ORACLE_SCRIPT=true`,
  which marks it Oracle-maintained. schemagate skips Oracle-maintained schemas by default, so the runner
  names the user's own schema explicitly.
- **The evaluator upper-cases the whole SQL,** string literals included, for the gold and the prediction
  alike, before running both.
- **The evaluator needs one worker.** Run with 4 workers, Oracle Free refused connections and most queries
  failed. With 1 worker the dry run scores 100.
- `gemini-2.5-flash_oracle.json` (first run) and `gemini-2.5-flash_oracle_rules.json` (re-run) have each
  prediction with `repaired`, `declined` and `correct`. `*.evaluator.txt` is UniQL's summary output.

## Misses with the wrong number of columns (2026-12-01)

Asked on r/LLMDevs: how many of the misses return the wrong number of columns, and could a check catch
them without the gold query? `benchmarks/uniql_oracle_column_shape.py` counts select-list items in the
predicted and the gold SQL of the listed run (`gemini-3.8-flash_oracle_20261112.json`) with sqlglot.
Nothing is executed and no model is called.

| | questions | same count as gold | more columns | fewer columns | not countable (`SELECT *`) |
|---|---|---|---|---|---|
| misses | 538 | 452 | 31 | 53 | 2 |
| correct | 996 | 996 | 0 | 0 | 0 |

So 84 of the 538 misses differ from gold in column count, and no correct answer does. What a check
could see from the SQL and the question alone, without gold:

| | misses |
|---|---|
| the query joins columns with `\|\|` (a full name) where gold keeps them separate | 10 |
| the extra column is the ORDER BY key | 2 |
| the question asks for one value and the query returns an aggregate plus other columns | 2 |
| nothing visible: which columns to return is a reading of the question | 70 |

That is 14 of 84. The other 70 are judgment calls the question does not settle: "Which driver has the
fastest lap time? Please give their forenames and surnames" has a gold that also returns the lap time;
"Which users have the highest number of views?" has a gold that returns the id and the display name. A
column-count check is therefore not a cheap win on this set. The one rule worth trying is "return name
parts as separate columns", which covers 10 misses (0.65 points if every one then matched); it has not
been run.
