# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Command line: try schemagate in thirty seconds without writing any code.

    schemagate demo                                  # bundled schema, no database
    schemagate demo "things we're running out of"    # your own question against it
    schemagate select "revenue by month" --url postgresql://localhost/app
    schemagate select "salary by employee" --url ... --principal okta:jdoe --role finance
    schemagate studio --url postgresql://localhost/app   # the Studio page, locally
    schemagate certify postgresql://user:pw@host/db  # end-to-end check on your engine

Everything printed is what your application would get from ``Catalog``.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List, Optional

from . import __version__
from .catalog import Catalog
from .identity import IdentityError, Principal


def _principal(args) -> Optional[Principal]:
    if not args.principal:
        return None
    try:
        return Principal(args.principal, roles=frozenset(args.role or []))
    except IdentityError as e:
        sys.exit(f"schemagate: {e}")


def _print_selection(sel, show_prompt: bool, show_explain: bool) -> None:
    print(f"{len(sel)} of {sel.total_objects} objects selected")
    print()
    if show_explain:
        print(sel.explain())
        print()
    if show_prompt:
        print(sel.prompt_fragment())
    else:
        for name in sel.table_names:
            print(f"  {name}")


def _provider(args):
    """Build the provider the user asked for. Never picks one on its own.

    There is no default model id here and there will not be: they change
    often enough that a stale default fails with a confusing error months
    after it was written. `--provider auto` still needs `--model`; it only
    chooses which service by whichever API key is in the environment.
    """
    if not args.model:
        sys.exit("schemagate: --model is required with --provider "
                 "(model ids change too often to have a default)")
    from .ai import providers as _p
    classes = {"anthropic": _p.AnthropicProvider, "openai": _p.OpenAIProvider,
               "gemini": _p.GeminiProvider, "oci": _p.OCIGenAIProvider,
               "local": _p.LocalProvider}
    if args.provider == "auto":
        return _p.auto_provider(args.model)
    if args.provider in classes:
        return classes[args.provider](model=args.model)
    sys.exit(f"schemagate: unknown provider {args.provider!r}; use "
             "anthropic, openai, gemini, oci, local or auto")


def _reranker(args):
    """A model to order the shortlist, when asked for and only then."""
    if not getattr(args, "rerank", False):
        return None
    if not getattr(args, "provider", None) or args.provider == "none":
        sys.exit("schemagate: --rerank needs --provider and --model")
    return _provider(args)


def _memory(args, cat):
    """The memory for this run, from --memory or SCHEMAGATE_MEMORY; memory-only
    when neither is set, which then does nothing across runs -- stated, not
    hidden: a CLI invocation has nowhere to keep it without being asked."""
    from .learn import Memory
    flag = getattr(args, "memory", None)
    env = {"SCHEMAGATE_MEMORY": flag} if flag else None
    return Memory.from_env(cat.embedder, cat.name or "cli", env)


def _answer(cat, sel, question, args, url) -> None:
    """Selection is the library's job; this is the step after it.

    The SQL only ever sees the objects `select()` returned, which is what
    makes the identity boundary real: a table the caller may not see is not
    in the prompt, so the model cannot write SQL against it.

    With no API key this prints the prompt to paste into any chat window and
    stops -- the same escape hatch `describe --provider none` offers, because
    the benefit should not require a key.
    """
    from .answer import (UnsafeSQL, format_rows, generate_sql, run_sql,
                         sql_prompt)
    from .introspect import engine_from_url

    # engine_from_url, not create_engine: selection reflected through it, so
    # SCHEMAGATE_CONNECT_ARGS (an Autonomous Database wallet) applied there --
    # and then the answer opened a second connection without it and failed
    # with DPY-4001 "no credentials specified" after the SQL was written.
    engine = engine_from_url(url) if isinstance(url, str) else url
    fragment = sel.prompt_fragment()
    dialect = engine.dialect.name

    memory = _memory(args, cat)
    examples = memory.examples_for(question, visible=sel.table_names)

    if args.provider in (None, "none"):
        print("\n-- no --provider given; paste this into any chat, then run the")
        print("-- SQL it gives you with:  schemagate ... --sql \"SELECT ...\"\n")
        print(sql_prompt(question, fragment, dialect, examples=examples))
        return

    try:
        provider = _provider(args)
        sql = generate_sql(provider, question, fragment, dialect, examples=examples)
    except UnsafeSQL as e:
        sys.exit(f"schemagate: refused the generated SQL -- {e}")
    except Exception as e:
        sys.exit(f"schemagate: {type(e).__name__}: {e}")

    # Say who wrote the SQL. `--provider auto` picks by whichever API key is
    # in the environment, so without this the user cannot tell which service
    # just received their schema -- which is exactly the thing to be clear
    # about.
    print(f"\n-- SQL written by {type(provider).__name__.replace('Provider', '')}"
          f" / {args.model}, from {len(sel.objects)} tables")
    print(f"{sql}\n")
    try:
        cols, rows = run_sql(engine, sql, limit=args.limit)
    except UnsafeSQL as e:
        sys.exit(f"schemagate: refused the generated SQL -- {e}")
    print(format_rows(cols, rows))
    # It ran. Keep the question and the query -- never the rows -- so the
    # next similar question starts from this one.
    memory.remember(question, sql, source="cli")


def _run_sql_only(args, url) -> int:
    """`--sql` runs a query you supply, through the same read-only guard."""
    from .answer import UnsafeSQL, format_rows, run_sql
    from .introspect import engine_from_url
    try:
        cols, rows = run_sql(engine_from_url(url), args.sql, limit=args.limit)
    except UnsafeSQL as e:
        sys.exit(f"schemagate: refused that SQL -- {e}")
    print(format_rows(cols, rows))
    return 0


def cmd_setup(args) -> int:
    from .own_ai import setup
    return setup(show=args.show, off=args.off)


def cmd_demo(args) -> int:
    from .demo_schema import demo_catalog

    cat = demo_catalog()
    url = cat._demo_url

    questions = [args.question] if args.question else [
        "total revenue by month last year",
        "which customers owe us money",
        "salary and pay grade by employee",
    ]
    principal = _principal(args) or Principal("demo:analyst")
    print(f"schemagate {__version__} -- demo schema, {len(cat._docs)} objects, "
          f"caller {principal.subject} roles={sorted(principal.roles) or '-'}")
    print("hr_compensation is restricted to the 'payroll' role.\n")
    for question in questions:
        print(f"> {question}")
        sel = cat.select(question, top_k=args.top_k, principal=principal,
                         reranker=_reranker(args))
        _print_selection(sel, args.prompt, args.explain)
        if args.answer:
            _answer(cat, sel, question, args, url)
        print()
    if not args.question:
        print("Try:  schemagate demo \"things we're running out of\"")
        print("      schemagate demo \"salary by employee\" --principal okta:hr --role payroll")
        print("      schemagate demo --prompt      # the DDL your model would receive")
    return 0


def _safe_url(url: str) -> str:
    try:
        from sqlalchemy.engine import make_url
        return make_url(url).render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001
        return "the database"


def _open(args) -> Catalog:
    try:
        cat = Catalog().bootstrap(args.url, include=args.include or None,
                                  exclude=args.exclude or None,
                                  schemas=getattr(args, "schema", None) or None,
                                  sample_values=getattr(args, "values", False))
    except (OSError, ConnectionError) as e:
        # a reset or refused socket (an Autonomous Database answers plain TCP with
        # a reset): the user needs the URL it tried, without the password, and the
        # cause - not a driver traceback
        sys.exit(f"schemagate: could not connect to {_safe_url(args.url)}: {e}")
    except Exception as e:  # noqa: BLE001
        name = type(e).__name__
        if "Operational" in name or "DBAPI" in name or "Interface" in name or "Database" in name:
            first = str(e).strip().splitlines()[0] if str(e).strip() else name
            sys.exit(f"schemagate: could not connect to {_safe_url(args.url)}: {first}")
        raise

    if getattr(args, "config", None):
        from . import config as _config
        try:
            _config.apply(cat, _config.load(args.config))
        except (ValueError, KeyError) as e:
            # a misspelled block, table or column in the file: the loader refuses
            # it on purpose, and the user needs the reason, not a traceback
            msg = str(e.args[0]) if e.args else str(e)
            if not msg.startswith(args.config):       # load() names the file already
                msg = f"{args.config}: {msg}"
            sys.exit(f"schemagate: --config {msg}")
    # After --config on purpose: the database's own grants are the source of
    # truth for who may see an object, and a hand-written file should not be
    # able to quietly re-open something the server has revoked.
    if getattr(args, "restrict_from_grants", False):
        from .grants import restrict_from_grants
        from .introspect import engine_from_url
        engine = engine_from_url(args.url)
        rep = restrict_from_grants(cat, engine, report=True)
        print(rep, file=sys.stderr)
        # Then the half the grants cannot see: objects under a row-level
        # policy are flagged, probed per role where the server allows it, and
        # the views that bypass the policy are named.
        from .rls import restrict_from_policies
        print(restrict_from_policies(cat, engine, report=True), file=sys.stderr)
    # The catalogue, without being asked for it. Last, so a hint from
    # --config or a comment from the database is never overwritten, and
    # after grants so nothing a caller may not see is ever described. With
    # no API key this is a no-op; SCHEMAGATE_AUTO_DESCRIBE=0 turns it off.
    from .ai.auto import ensure_described
    from sqlalchemy.engine import make_url
    try:
        label = make_url(args.url).render_as_string(hide_password=True)
    except Exception:                                            # noqa: BLE001
        label = None
    ensure_described(cat, cache_path=getattr(args, "cache", None), label=label)
    return cat


def _resolved_principal(args) -> Optional[Principal]:
    """``--principal`` with no ``--role``, and a ``groups`` block in
    ``--config``: ask the directory. Explicit ``--role`` wins on the command
    line, because the operator typing it is the one doing the checking."""
    who = _principal(args)
    if who is None or args.role or not getattr(args, "config", None):
        return who
    from . import config as _config
    try:
        groups = _config.groups_from(_config.load(args.config), default_url=args.url)
        return groups.resolve(who) if groups is not None else who
    except IdentityError as e:
        sys.exit(f"schemagate: {e}")


def cmd_select(args) -> int:
    if getattr(args, "sql", None):
        return _run_sql_only(args, args.url)
    cat = _open(args)
    sel = cat.select(args.question, top_k=args.top_k, principal=_resolved_principal(args),
                     expand_fks=not args.no_fk, reranker=_reranker(args),
                     # tables that answered similar questions before; select()
                     # applies this caller's visibility to them like any pin
                     remembered=_memory(args, cat).tables_for(args.question))
    _print_selection(sel, args.prompt, args.explain)
    if args.answer:
        _answer(cat, sel, args.question, args, args.url)
    return 0


def cmd_studio(args) -> int:
    from .studio import main as studio_main
    return studio_main(url=args.url, host=args.host, port=args.port,
                       open_browser=not args.no_browser,
                       include=args.include or None, exclude=args.exclude or None,
                       config=args.config,
                       restrict_from_grants=args.restrict_from_grants,
                       sample_values=args.values,
                       allow_remote_connect=args.allow_connect,
                       demo=args.demo, forget=args.forget,
                       remember_connection=args.remember)


def _provider_from_args(name: str, model: Optional[str]):
    """The model client for ``--provider NAME --model ID``; exits with a message on a bad pair."""
    from .ai import providers as _p
    if not model:
        sys.exit("schemagate: --model is required with --provider (model ids change; pick one)")
    classes = {"anthropic": _p.AnthropicProvider, "openai": _p.OpenAIProvider,
               "gemini": _p.GeminiProvider, "oci": _p.OCIGenAIProvider,
               "local": _p.LocalProvider}
    if name == "auto":
        return _p.auto_provider(model)
    if name not in classes:
        sys.exit(f"schemagate: unknown provider {name!r}; use anthropic, openai, gemini, oci, local or auto")
    kwargs = {"model": model}
    if name == "oci":
        # On an OCI instance there is no ~/.oci/config: the machine
        # authenticates as itself. OCI_CLI_AUTH is the variable every
        # other OCI tool reads for this, so honour it here too --
        # without it a VM-side `describe --provider oci` fails with
        # ConfigFileNotFound and the catalog is silently left empty.
        auth = os.environ.get("OCI_CLI_AUTH")
        if auth:
            kwargs["auth"] = auth
    return classes[name](**kwargs)   # key from its env var


def cmd_optimize(args) -> int:
    """Find a faster query that returns the same rows; print it with both timings."""
    import json
    from sqlalchemy import create_engine

    from .answer import UnsafeSQL
    from .optimize import OptimizeError, optimize

    if args.file:
        with open(args.file, encoding="utf-8") as fh:
            sql = fh.read()
    elif args.sql:
        sql = args.sql
    else:
        sys.exit("schemagate: give the query as an argument or with --file")
    provider = _provider_from_args(args.provider, args.model)
    engine = create_engine(args.url)
    try:
        r = optimize(engine, sql, provider, rounds=args.rounds, timeout=args.timeout, time_budget=args.budget)
    except (UnsafeSQL, OptimizeError) as e:
        sys.exit(f"schemagate: {e}")
    if args.json:
        print(json.dumps(r.to_dict(), indent=2, default=str))
        return 0 if r.improved else 1
    if r.improved:
        print(f"-- {r.speedup}x faster: {r.original_ms:.1f} ms -> {r.optimized_ms:.1f} ms ({r.timing} time), "
              "same rows on the current data. Review before using it in production.")
    else:
        print(f"-- no rewrite was both identical and faster ({len(r.attempts)} tried); original returned")
    for w in r.warnings:
        print(f"-- note: {w}")
    print(r.sql)
    return 0 if r.improved else 1


def cmd_describe(args) -> int:
    """Descriptions without an API key: print a prompt, paste it into any
    chat, save the JSON reply, apply it. Or with a key, call a provider."""
    import json
    from . import config as _config

    cat = _open(args)
    if args.apply:
        with open(args.apply, encoding="utf-8") as fh:
            raw = fh.read().strip()
        # tolerate a reply wrapped in ```json fences
        if raw.startswith("```"):
            raw = raw.strip("`")
            raw = raw[raw.find("{"):raw.rfind("}") + 1]
        try:
            reply = json.loads(raw)
        except json.JSONDecodeError as e:
            sys.exit(f"schemagate: {args.apply} is not JSON: {e}")
        if not isinstance(reply, dict):
            sys.exit("schemagate: reply must be a JSON object of name -> description")
        known = {d.qname for d in cat.objects()} | {d.name for d in cat.objects()}
        unknown = [k for k in reply if k not in known]
        applied = cat.describe(reply, only_missing=False)
        keep = {k: v for k, v in reply.items() if k in known}
        n = _config.merge_descriptions(args.config, keep) if args.config else applied
        print(f"applied {applied} description(s)"
              + (f"; saved to {args.config}" if args.config else "")
              + (f"; {len(unknown)} name(s) not in catalog: {', '.join(unknown[:5])}" if unknown else ""))
        if not args.config:
            print("tip: add --config catalog.json to keep them for select/studio/MCP")
        return 0 if n or applied else 1
    # `--provider none` is spelled out in the docs as the no-key path, and it
    # used to fail asking for a --model it would never use. Absent and "none"
    # both mean the same thing: print the prompt, do not call anyone.
    if args.provider and args.provider != "none":
        from .ai import SchemaDescriber
        provider = _provider_from_args(args.provider, args.model)
        describer = SchemaDescriber(provider, cache_path=args.cache)
        n = cat.describe(describer, only_missing=not args.all)
        got = {d.qname: d.description for d in cat.objects() if d.description}
        if args.config:
            _config.merge_descriptions(args.config, got)
        print(f"described {n} object(s)" + (f"; saved to {args.config}" if args.config else ""))
        return 0
    prompt = cat.describe_prompt(only_missing=not args.all)
    if not prompt:
        print("nothing to describe: every object already has a comment or hint", file=sys.stderr)
        return 0
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(prompt)
        print(f"wrote {args.out} -- paste it into any chat, save the JSON reply, then:\n"
              f"  schemagate describe --url ... --apply reply.json --config catalog.json", file=sys.stderr)
    else:
        sys.stdout.write(prompt)
    return 0


def _history(path: str):
    """(question, sql) pairs from a JSONL or CSV file."""
    import csv as _csv
    import json as _json
    out = []
    if path.lower().endswith(".csv"):
        with open(path, encoding="utf-8-sig", newline="") as fh:
            for row in _csv.DictReader(fh):
                q = row.get("question") or row.get("Question")
                s = row.get("sql") or row.get("SQL") or row.get("query")
                if q and s:
                    out.append((q, s))
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                e = _json.loads(line)
                if e.get("question") and (e.get("sql") or e.get("tables")):
                    out.append((e["question"], e.get("sql") or e["tables"]))
    return out


def cmd_audit(args) -> int:
    from . import pq
    try:
        if args.action == "keygen":
            pw = None
            if args.passphrase_env:
                pw = os.environ.get(args.passphrase_env)
                if not pw:
                    sys.exit(f"schemagate: {args.passphrase_env} is empty; set the passphrase there first")
            priv, pub = pq.generate_keypair(args.out or ".", pw.encode("utf-8") if pw else None)
            print(f"private key: {priv}   (keep it secret; the server signs with it)")
            print(f"public key:  {pub}   (give it to whoever verifies the log)")
            print(f"\nsign:   SCHEMAGATE_AUDIT_LOG=1 SCHEMAGATE_AUDIT_SIGNING_KEY={priv} python -m schemagate.mcp_server")
            print(f"verify: schemagate audit verify <audit.jsonl> --public-key {pub}")
            return 0
        if not args.logs:
            sys.exit(f"schemagate: audit {args.action} needs at least one log file")
        if args.action == "head":
            h = pq.head_of(args.logs)
            if not h:
                sys.exit("schemagate: no signed records in that log")
            print(h)
            return 0
        if not args.public_key:
            sys.exit(f"schemagate: audit {args.action} needs --public-key")
        if args.action == "receipt":
            if len(args.logs) < 2:
                sys.exit("schemagate: audit receipt needs the saved answer (or receipt) and then the log file(s)")
            try:
                answer = json.loads(open(args.logs[0], encoding="utf-8").read())
            except ValueError:
                sys.exit(f"schemagate: {args.logs[0]} is not JSON")
            if isinstance(answer, dict) and isinstance(answer.get("result"), dict):
                answer = answer["result"]                 # a saved MCP reply wraps the tool's answer
            if not isinstance(answer, dict):
                sys.exit(f"schemagate: {args.logs[0]} is not a saved answer or receipt")
            out = pq.check_receipt(answer, args.logs[1:], pq.load_verifier(args.public_key))
            if args.json:
                print(json.dumps(out, indent=2))
                return 0 if out["ok"] else 1
            r = out.get("record") or {}
            if out["ok"]:
                print(f"OK  record {r.get('seq')} is in the signed log, unchanged ({pq.ALGORITHM})")
            else:
                print("FAILED  " + "; ".join(out["problems"]))
                if r:
                    print("    the record as the log holds it now (it did not check out, so do not rely on it):")
            if r:
                who = r.get("principal") or "(no principal given)"
                roles = ", ".join(r.get("roles") or []) or "none"
                print(f"    when     {r.get('ts')}")
                print(f"    who      {who}   roles: {roles}")
                print(f"    tool     {r.get('tool')}")
                if r.get("sql"):
                    print(f"    sql      {r['sql']}")
                if r.get("tables"):
                    print(f"    tables   {', '.join(r['tables'])}")
                if r.get("refused"):
                    print(f"    refused  {r['refused']}")
                elif "row_count" in r:
                    print(f"    rows     {r['row_count']}" + ("  (truncated)" if r.get("truncated") else ""))
                if out.get("result_checked") and out["ok"]:
                    print("    result   these are the rows that record was written about")
                elif not out.get("result_checked"):
                    print("    result   not checked (no rows in the file given)")
            return 0 if out["ok"] else 1
        rep = pq.verify_files(args.logs, pq.load_verifier(args.public_key), head=args.head)
    except (RuntimeError, ValueError, FileExistsError, FileNotFoundError) as e:
        sys.exit(f"schemagate: {e}")
    if args.json:
        print(json.dumps(rep.to_dict(), indent=2))
    elif rep.ok:
        print(f"OK  {rep.records} signed records ({pq.ALGORITHM}), seq {rep.first_seq}..{rep.last_seq}, "
              "no edits, gaps or reordering")
        if rep.unsigned_before:
            print(f"    {rep.unsigned_before} earlier records were written before signing was switched on")
        print(f"    head {rep.head}   (keep this elsewhere; verify --head checks the log still reaches it)")
    else:
        print(f"FAILED  {len(rep.problems)} problem(s); the first:")
        for p in rep.problems[:5]:
            print(f"  {p['file']}:{p['line']}  {p['reason']}" + (f"  (seq {p['seq']})" if p.get("seq") is not None else ""))
    return 0 if rep.ok else 1


def _backend(url: str) -> Optional[str]:
    """The SQLAlchemy dialect name of a URL, or None if it is not one."""
    from sqlalchemy.engine import make_url
    try:
        return make_url(url).get_backend_name()
    except Exception:                                            # noqa: BLE001
        return None


def _learn_from_log(cat, args, dialect) -> None:
    """``--query-log``: the engine's statement store, or a file. Reported on stderr; never fatal."""
    source = getattr(args, "query_log", None)
    if not source:
        return
    from .querylog import LogUnavailable
    engine = None
    try:
        if source == "engine":
            from .introspect import engine_from_url
            engine = engine_from_url(args.url)
            source = engine
        print(cat.learn_from_log(source, dialect=dialect), file=sys.stderr)
    except LogUnavailable as e:
        print(f"query log: {e}", file=sys.stderr)
    finally:
        if engine is not None:
            engine.dispose()


def cmd_graph(args) -> int:
    """Print or write the schema as a property graph, for one caller."""
    cat = _open(args)
    dialect = _backend(args.url)
    _learn_from_log(cat, args, dialect)
    if not args.no_pull:
        cat.pull_concepts(apply=True, dialect=dialect)
    who = _resolved_principal(args)
    g = cat.graph(who, dialect=dialect)
    if args.format == "sql":
        try:
            text = cat.create_graph_sql(who, dialect=dialect, name=args.graph_name)
        except ValueError as e:
            sys.exit(f"schemagate: {e}")
    else:
        text = g.to_graphml() if args.format == "graphml" else g.to_json()
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text)
    print(g.summary(), file=sys.stderr)
    for note in g.notes:
        print(f"note: {note}", file=sys.stderr)
    return 0


def cmd_ontology(args) -> int:
    from . import config as _config
    if args.save and not args.config:
        sys.exit("schemagate: --save needs --config catalog.json to save into")
    cat = _open(args)
    onto = cat.ontology
    if args.action == "check":
        problems = onto.check()
        print(f"{len(onto)} concept(s)")
        for p in problems:
            print(f"  {p}")
        return 1 if any("claimed by" not in p for p in problems) else 0
    if args.action == "show":
        for c in onto.concepts.values():
            maps = ", ".join(list(c.objects) + [f"{q}.{col}" for q, col in c.columns]) or "-"
            extra = f"  [also: {', '.join(c.synonyms)}]" if c.synonyms else ""
            rule = f"  where {c.filter}" if c.filter else ""
            up = f"  < {', '.join(c.broader)}" if c.broader else ""
            print(f"{c.name}{extra} -> {maps}{rule}{up}  ({c.source})")
        return 0
    if args.action == "import":
        if not (args.fmt and args.file):
            sys.exit("schemagate: ontology import needs --from dbt|snowflake|csv and a file")
        from . import ontology_io
        fn = {"dbt": ontology_io.import_dbt, "snowflake": ontology_io.import_snowflake,
              "csv": ontology_io.import_csv}[args.fmt]
        report = fn(cat, args.file)
        print(report)
        new = {k: v for k, v in onto.to_dict()["concepts"].items() if k in set(report.added)}
        if report.examples:
            print(f"{len(report.examples)} verified question(s) found; learning from them")
            for s in cat.learn_concepts(report.examples, apply=True):
                new.setdefault(s["phrase"], onto.to_dict()["concepts"][s["phrase"]])
        if args.save:
            print(f"saved {_config.merge_concepts(args.config, new)} concept(s) to {args.config}")
        else:
            print(json.dumps({"ontology": {"concepts": new}}, indent=2, ensure_ascii=False))
        return 0
    if args.action == "pull":
        _learn_from_log(cat, args, _backend(args.url))
        report = cat.pull_concepts(apply=True, dialect=_backend(args.url))
        print(report)
        concepts = onto.to_dict()["concepts"]
        new = {p.name: concepts[p.name] for p in report.proposals if p.name in concepts}
        if args.save:
            print(f"saved {_config.merge_concepts(args.config, new)} concept(s) to {args.config}")
        else:
            print(json.dumps({"ontology": {"concepts": new}}, indent=2, ensure_ascii=False))
        return 0
    # suggest
    if args.memory:
        from .learn import Memory, default_path
        path = default_path(cat.name) if args.memory in ("1", "default") else args.memory
        history = Memory(cat.embedder, path=path)
    elif args.file:
        history = _history(args.file)
    else:
        sys.exit("schemagate: ontology suggest needs --memory PATH|1 or a history file")
    found = cat.learn_concepts(history, apply=args.save)
    for s in found:
        print(f"{s['support']:4d}  {s['precision']:.2f}  {s['phrase']!r} -> {s['object']}")
    if not found:
        print("no suggestions: the history is too short or too varied (each phrase needs 2+ questions)")
    if args.save and found:
        concepts = onto.to_dict()["concepts"]
        print(f"saved {_config.merge_concepts(args.config, {s['phrase']: concepts[s['phrase']] for s in found})} "
              f"concept(s) to {args.config}")
    return 0


def cmd_certify(args) -> int:
    """Run the dialect certification against a real database.

    This used to shell out to `scripts/certify_dialect.py`, located relative
    to the installed module -- a path that only exists in a git checkout. Every
    pip user got a link to GitHub rather than a run, which made the subcommand
    advertise something it could not do.
    """
    import traceback

    if getattr(args, "golden", None) is not None:
        # The user's own schema, not the fixture: questions written from each
        # table's words, run through select(), tables nothing can reach named.
        from .golden import main as golden_main
        provider = _provider(args) if getattr(args, "provider", None) and args.provider != "none" else None
        cat = _open(args)
        return golden_main(cat, questions_path=args.golden or None, save_path=args.save,
                           top_k=args.top_k, provider=provider, principal=_resolved_principal(args))

    from .certify import main as certify_main
    try:
        return certify_main(args.url)
    except Exception:
        traceback.print_exc()
        return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="schemagate",
        description="Identity-scoped schema selection for NL2SQL.")
    parser.add_argument("--version", action="version", version=f"schemagate {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--top-k", type=int, default=6, metavar="N")
        p.add_argument("--principal", metavar="SOURCE:ID",
                       help="caller identity, e.g. okta:jdoe")
        p.add_argument("--role", action="append", metavar="ROLE",
                       help="repeatable")
        p.add_argument("--prompt", action="store_true",
                       help="print the DDL fragment instead of names")
        p.add_argument("--explain", action="store_true",
                       help="show score and reason per object")
        p.add_argument("--answer", action="store_true",
                       help="write the SQL and run it, not just pick tables")
        p.add_argument("--provider", metavar="NAME",
                       help="anthropic, openai, gemini, oci, local or auto. "
                            "Omit with --answer to print a prompt to paste")
        p.add_argument("--model", metavar="ID",
                       help="model id for --provider")
        p.add_argument("--limit", type=int, default=50, metavar="N",
                       help="rows to show from --answer (default 50)")
        p.add_argument("--restrict-from-grants", action="store_true",
                       help="set object visibility from the database's own "
                            "GRANTs instead of a hand-written map")
        p.add_argument("--rerank", action="store_true",
                       help="let the model order the shortlist. The maths "
                            "still narrows hundreds of objects to ~20 for "
                            "free; this fixes the ordering, which is where "
                            "matching on names is weakest")
        p.add_argument("--values", action="store_true",
                       help="also read the distinct values of short string "
                            "columns, so the model does not have to guess "
                            "whether a status reads 'denied' or 'DENIED'")

    setup = sub.add_parser("setup", help="optional: use your own AI model and key to help pick the tables")
    setup.add_argument("--show", action="store_true", help="say which model is set up, and change nothing")
    setup.add_argument("--off", action="store_true", help="remove the saved model and key")
    setup.set_defaults(func=cmd_setup)

    demo = sub.add_parser("demo", help="run against the bundled schema")
    demo.add_argument("question", nargs="?")
    common(demo)
    demo.set_defaults(func=cmd_demo)

    select = sub.add_parser("select", help="select against your database")
    select.add_argument("question", nargs="?")
    select.add_argument("--url", required=True, help="SQLAlchemy URL")
    select.add_argument("--sql", metavar="SELECT",
                        help="run this read-only SQL instead of selecting; "
                             "for pasting back what a chat window wrote")
    select.add_argument("--include", action="append", metavar="PATTERN")
    select.add_argument("--exclude", action="append", metavar="PATTERN")
    select.add_argument("--schema", action="append", metavar="NAME")
    select.add_argument("--no-fk", action="store_true",
                        help="disable foreign-key expansion")
    select.add_argument("--config", metavar="JSON",
                        help="restrict / hint / describe blocks (see schemagate.config)")
    select.add_argument("--memory", metavar="PATH|1",
                        help="remember question -> SQL pairs that ran, and use them: "
                             "a file path, or 1 for ~/.schemagate/memory/. Off by default")
    common(select)
    select.set_defaults(func=cmd_select)

    studio = sub.add_parser("studio", help="open the Studio page on a database")
    studio.add_argument("--url", help="SQLAlchemy URL; omit for the bundled demo")
    studio.add_argument("--host", default="127.0.0.1")
    studio.add_argument("--port", type=int, default=8770)
    studio.add_argument("--no-browser", action="store_true")
    studio.add_argument("--include", action="append", metavar="PATTERN")
    studio.add_argument("--exclude", action="append", metavar="PATTERN")
    studio.add_argument("--config", metavar="JSON",
                        help="restrict / hint / describe blocks (see schemagate.config)")
    studio.add_argument("--restrict-from-grants", action="store_true",
                        help="set object visibility from the database's own GRANTs")
    studio.add_argument("--values", action="store_true",
                        help="read the distinct values of short, non-personal "
                             "columns so the model does not guess whether a "
                             "status reads 'denied' or 'DENIED'")
    # `--allow-remote-connect` read as "let someone control this remotely",
    # which is not what it does -- it lets the page hand the server a database
    # URL. The clearer name is the one documented; the original stays as a
    # hidden alias because it shipped in 0.1.14.
    # `None` rather than False: main() reads it as "decide from the bind
    # address". An explicit flag either way still wins.
    studio.add_argument("--allow-connect", "--allow-remote-connect",
                        dest="allow_connect", action="store_true", default=None,
                        help="let the Connect panel open a database typed into "
                             "the page. On by default on localhost; needed "
                             "when serving on any other address, where anyone "
                             "who can reach the page could make this server "
                             "connect to hosts only it can see")
    studio.add_argument("--no-connect", dest="allow_connect",
                        action="store_false",
                        help="turn the Connect panel off, even on localhost")
    studio.add_argument("--demo", action="store_true",
                        help="open on the bundled 42-object sample schema "
                             "instead of an empty page. Without --url or "
                             "--demo the Studio starts with nothing loaded "
                             "and waits for you to connect")
    # A remembered connection is replayed on the next start, so restarting the
    # Studio does not mean retyping a wallet directory and two passwords. It
    # is off unless asked for: the file can hold a database password, and this
    # is a tool that otherwise stores nothing.
    studio.add_argument("--remember", action="store_true",
                        help="save the connection to ~/.schemagate/"
                             "connection.json (0600) and reconnect to it on "
                             "the next start. Includes the database and "
                             "wallet passwords; off by default")
    studio.add_argument("--forget", action="store_true",
                        help="delete the remembered connection and exit")
    studio.set_defaults(func=cmd_studio)

    describe = sub.add_parser(
        "describe",
        help="AI descriptions for your objects -- with a key, or with none",
        description="Without --provider or --apply, prints a prompt: paste it into "
                    "any chat (ChatGPT, Gemini, a local model), save the JSON "
                    "reply, then run again with --apply reply.json. No API key needed.")
    describe.add_argument("--url", required=True, help="SQLAlchemy URL")
    describe.add_argument("--include", action="append", metavar="PATTERN")
    describe.add_argument("--exclude", action="append", metavar="PATTERN")
    describe.add_argument("--schema", action="append", metavar="NAME")
    describe.add_argument("--config", metavar="JSON",
                          help="catalog config to read hints from and save descriptions into")
    describe.add_argument("--out", metavar="FILE", help="write the prompt here instead of stdout")
    describe.add_argument("--apply", metavar="REPLY.json", help="the chat's JSON reply to apply")
    describe.add_argument("--all", action="store_true",
                          help="include objects that already have a comment or hint")
    describe.add_argument("--provider", metavar="NAME",
                          help="anthropic | openai | gemini | oci | local | auto -- key from the environment; "
                               "oci uses ~/.oci/config, local needs no key at all")
    describe.add_argument("--model", metavar="ID", help="model id for --provider")
    describe.add_argument("--cache", metavar="FILE", help="description cache for --provider")
    describe.set_defaults(func=cmd_describe)

    optimize_p = sub.add_parser(
        "optimize",
        help="make a slow query faster -- only a rewrite proven to return the same rows",
        description="Asks a model for rewrites of one read, keeps only those that return the same rows "
                    "on your database and are measurably faster, and prints the fastest (or the original). "
                    "Read-only and rolled back; every check runs the query again, so point --url at a replica "
                    "if it is expensive. See docs/optimize.md.")
    optimize_p.add_argument("sql", nargs="?", help="the query (or use --file)")
    optimize_p.add_argument("--file", metavar="SQL", help="read the query from this file")
    optimize_p.add_argument("--url", required=True, help="SQLAlchemy URL")
    optimize_p.add_argument("--provider", required=True, metavar="NAME",
                            help="anthropic | openai | gemini | oci | local | auto -- key from the environment")
    optimize_p.add_argument("--model", required=True, metavar="ID", help="model id for --provider")
    optimize_p.add_argument("--rounds", type=int, default=3, help="model calls at most (default 3)")
    optimize_p.add_argument("--timeout", type=float, default=120.0, help="seconds per statement (default 120)")
    optimize_p.add_argument("--budget", type=float, default=600.0, help="seconds in total (default 600)")
    optimize_p.add_argument("--json", action="store_true", help="print the full result, every attempt included")
    optimize_p.set_defaults(func=cmd_optimize)

    def _query_log_option(p):
        p.add_argument("--query-log", nargs="?", const="engine", metavar="FILE",
                       help="also learn joins from the database's own query log (pg_stat_statements, "
                            "performance_schema, V$SQL, dm_exec_query_stats; needs the privilege to read it), "
                            "or from FILE, a file of SQL. Values are never kept")

    onto = sub.add_parser(
        "ontology",
        help="your business vocabulary: check it, show it, import it, learn it",
        description="Concepts live in the 'ontology' block of catalog.json. "
                    "import and suggest print what they found; with --config they also save it there.")
    onto.add_argument("action", choices=("check", "show", "import", "suggest", "pull"))
    onto.add_argument("file", nargs="?", help="import: the file to read; suggest: a history file "
                                              "(JSONL with question and sql, or CSV with those columns)")
    onto.add_argument("--url", required=True, help="SQLAlchemy URL")
    onto.add_argument("--config", metavar="JSON", help="catalog.json to read, and save into")
    onto.add_argument("--from", dest="fmt", choices=("dbt", "snowflake", "csv"),
                      help="import: dbt semantic_manifest.json, a Snowflake semantic model, or a glossary CSV")
    onto.add_argument("--memory", metavar="PATH|1", help="suggest: learn from schemagate's query memory")
    onto.add_argument("--save", action="store_true",
                      help="import/suggest/pull: write the result into --config (otherwise only printed)")
    onto.add_argument("--include", action="append", metavar="PATTERN")
    onto.add_argument("--exclude", action="append", metavar="PATTERN")
    onto.add_argument("--schema", action="append", metavar="NAME")
    _query_log_option(onto)
    onto.set_defaults(func=cmd_ontology)

    graph = sub.add_parser(
        "graph",
        help="the schema as a property graph: tables, columns, joins and concepts",
        description="Built from the database with no file and no model call, for one caller: "
                    "nothing they may not see is a node or an edge.")
    graph.add_argument("--url", required=True, help="SQLAlchemy URL")
    graph.add_argument("--config", metavar="JSON", help="catalog.json to read")
    graph.add_argument("--format", choices=("json", "graphml", "sql"), default="json",
                       help="sql: CREATE PROPERTY GRAPH for Oracle 23ai and later, "
                            "printed for review and never run")
    graph.add_argument("--graph-name", default="schemagate_graph", metavar="NAME",
                       help="the graph's name in --format sql")
    graph.add_argument("--out", metavar="FILE", help="write here instead of printing")
    graph.add_argument("--no-pull", action="store_true",
                       help="leave out concepts implied by comments and view SQL")
    _query_log_option(graph)
    graph.add_argument("--principal", metavar="SOURCE:ID", help="caller identity, e.g. okta:jdoe")
    graph.add_argument("--role", action="append", metavar="ROLE", help="repeatable")
    graph.add_argument("--restrict-from-grants", action="store_true",
                       help="set object visibility from the database's own GRANTs")
    graph.add_argument("--include", action="append", metavar="PATTERN")
    graph.add_argument("--exclude", action="append", metavar="PATTERN")
    graph.add_argument("--schema", action="append", metavar="NAME")
    graph.set_defaults(func=cmd_graph)

    audit = sub.add_parser(
        "audit",
        help="quantum-safe signed audit log: make a key, verify a log, print its head",
        description="Every audited call can be chained and signed with ML-DSA-65 (NIST FIPS 204). "
                    "keygen makes the key pair; run the server with SCHEMAGATE_AUDIT_SIGNING_KEY=<private .pem>. "
                    "verify checks every record's hash, signature and place in the chain. "
                    "head prints the newest SEQ:HASH to keep somewhere else, so a later "
                    "verify --head can tell if the newest records were removed.")
    audit.add_argument("action", choices=("keygen", "verify", "head", "receipt"))
    audit.add_argument("logs", nargs="*", metavar="LOG",
                       help="verify/head: audit log files, oldest first (e.g. audit.jsonl.1 audit.jsonl)")
    audit.add_argument("--out", metavar="DIR", help="keygen: where to write the key pair (default: current directory)")
    audit.add_argument("--passphrase-env", metavar="VAR",
                       help="keygen: encrypt the private key with the passphrase in this environment variable")
    audit.add_argument("--public-key", metavar="PEM", help="verify: the public key (.pub.pem from keygen)")
    audit.add_argument("--head", metavar="SEQ:HASH", help="verify: a head printed earlier; fail if the log no longer has it")
    audit.add_argument("--json", action="store_true", help="verify: print the full report as JSON")
    audit.set_defaults(func=cmd_audit)

    certify = sub.add_parser(
        "certify", help="end-to-end check on a real engine, or your own schema's golden set",
        description="Without --golden: creates a small fixture on the engine, runs known questions "
                    "through every feature, drops the fixture. With --golden: writes a question per "
                    "table, foreign key and view from your schema's own words, runs them through "
                    "select(), and names the tables nothing can find. Nothing is created.")
    certify.add_argument("url")
    certify.add_argument("--golden", nargs="?", const="", metavar="FILE",
                         help="golden set on YOUR schema; with FILE (JSONL: question, tables) run those instead")
    certify.add_argument("--save", metavar="FILE", help="--golden: write the question set here (JSONL) to edit and rerun")
    certify.add_argument("--top-k", type=int, default=10, help="--golden: selection budget per question (default 10)")
    certify.add_argument("--provider", help="--golden: rewrite each question in a user's words with this model "
                                            "(anthropic|openai|gemini|oci|local|auto; needs --model)")
    certify.add_argument("--model", help="model id for --provider")
    certify.add_argument("--principal", help="--golden: run as this caller (see select)")
    certify.add_argument("--role", action="append")
    certify.add_argument("--include", action="append", metavar="PATTERN")
    certify.add_argument("--exclude", action="append", metavar="PATTERN")
    certify.add_argument("--schema", action="append", metavar="NAME")
    certify.add_argument("--config", metavar="JSON", help="--golden: restrict / hint / describe blocks")
    certify.add_argument("--restrict-from-grants", action="store_true")
    certify.set_defaults(func=cmd_certify)
    return parser


def default_argv() -> List[str]:
    """What bare `schemagate` means.

    The Studio, on the remembered connection if there is one, else on the
    bundled 42-object demo. It used to open on nothing: every fresh install
    landed on a blank page waiting for a URL, which is the least useful thing
    to hand someone who has just typed the name of the tool to see what it
    does. A remembered connection still wins, because someone who asked for
    that is not a first-timer.
    """
    from . import remember
    try:
        remembered = remember.default_connection() is not None
    except Exception:                                 # noqa: BLE001
        remembered = False                            # an unreadable store is not a URL
    return ["studio"] if remembered else ["studio", "--demo"]


def main(argv: Optional[List[str]] = None) -> int:
    # Bare `schemagate` opens the browser rather than printing usage. Someone
    # who has just installed this has a database and a question, not a
    # subcommand in mind, and an argparse usage dump is the least useful thing
    # to hand them at that moment.
    argv = sys.argv[1:] if argv is None else list(argv)
    if not argv:
        argv = default_argv()
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ImportError as e:
        from .connect import missing_driver_hint
        hint = missing_driver_hint(e)
        if not hint:
            raise
        print(f"schemagate: {hint}", file=sys.stderr)
        return 2
    except Exception as e:                       # noqa: BLE001 -- narrowed just below
        if type(e).__name__ != "ArgumentError" or "URL" not in str(e):
            raise
        # A malformed --url used to surface as a SQLAlchemy traceback.
        bad = getattr(args, "url", None)
        print(f"schemagate: {bad!r} is not a database URL. Use a SQLAlchemy URL such as "
              "postgresql://user@host/db or sqlite:///file.db; for the bundled demo "
              "schema, run `schemagate demo`.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
