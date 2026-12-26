# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""``schemagate studio``: the Studio page, served locally against your database.

    schemagate studio --url postgresql://localhost/app
    schemagate studio                       # bundled demo schema

Opens http://127.0.0.1:8770. The page is the same one published as the
public demo; the difference is that selection runs in this Python process
against your real catalog instead of in the browser against bundled
schemas. Nothing leaves your machine: the server binds to localhost and
makes no outbound requests.

Standard library only -- no web framework to install for a local tool.
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import pathlib
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional

from .catalog import Catalog
from .identity import IdentityError, Principal

_PAGE = pathlib.Path(__file__).with_name("studio.html")


def _estimate_tokens(text: str) -> int:
    """Same estimator as tests/bench.py, so the numbers match the README."""
    import re
    n = 0
    for piece in re.findall(r"[A-Za-z]+|[0-9]|[^\sA-Za-z0-9]", text):
        n += max(1, round(len(piece) / 4)) if piece.isalpha() else 1
    return n


#: Value sampling inside a connect. Deliberately shorter than the library
#: default: at this point someone is watching a button, and a catalog that
#: arrives now beats one with more values in it later. Everything sampled
#: before this is kept.
_CONNECT_SAMPLE_BUDGET = 10.0



def _label_url(spec):
    """A URL to name a saved spec by, resolved the same way connect() does."""
    try:
        from .connect import resolve
        url, _ = resolve(spec if spec.get("kind") else str(spec.get("url") or ""))
        return url
    except Exception:                                    # noqa: BLE001
        return str(spec.get("url") or "")


def _label_dialect(spec):
    kind = str(spec.get("kind") or "url").lower()
    if kind in ("wallet", "oracle-wallet", "ords"):
        return "oracle"
    if kind in ("url", "jdbc"):
        head = _label_url(spec).partition("://")[0].partition("+")[0]
        return head or "database"
    return kind


def _same_target(a, b):
    """Same database, ignoring the fields that are not about *where*."""
    keys = ("kind", "url", "jdbc", "wallet", "alias", "host", "port",
            "database", "service_name", "user", "schema")
    return all(str(a.get(k) or "") == str(b.get(k) or "") for k in keys)


def _describe_connection(url: str, body: Dict[str, Any], dialect: str) -> str:
    """`appdevdb on devrdsproxy.proxy-... as devadmin` -- never the password."""
    try:
        from sqlalchemy.engine import make_url
        u = make_url(url)
        host, db, user = u.host, u.database, u.username
    except Exception:                                    # noqa: BLE001
        host = db = user = None
    if not host and body.get("alias"):                   # Autonomous DB wallet
        host, db = body.get("alias"), None
    parts = [db or ""]
    if host:
        parts.append(f"on {host}")
    if user or body.get("user"):
        parts.append(f"as {user or body.get('user')}")
    label = " ".join(x for x in parts if x).strip()
    return f"{dialect} · {label}" if label else dialect


#: Objects shown to the model when the caller does not say.
_DEFAULT_TOP_K = 6

#: Only a selection this small gets a second, wider attempt after a refusal.
#: Above it, "cannot answer" is taken at its word.
_WIDEN_BELOW = 10


class StudioState:
    """One catalog, one optional described twin, served by the handlers."""

    def __init__(self, catalog: Catalog, title: str, blurb: str,
                 questions: Optional[List[str]] = None, engine=None):
        self.catalog = catalog
        self.title = title
        self.blurb = blurb
        self.questions = questions or []
        self.described: Optional[Catalog] = None
        #: Needed to run the SQL a model writes. Without it the page can still
        #: select and still hand you a prompt to paste -- it just cannot show
        #: you rows.
        self.engine = engine
        self.settings: Dict[str, Any] = {}
        self.provider_error: Optional[str] = None
        #: Connecting to a database is the one thing on this page that reaches
        #: outside the process, so it is refused unless the person who started
        #: the server said otherwise. A Studio bound to 0.0.0.0 with this open
        #: is a URL box on the internet that will connect anywhere and read a
        #: schema back -- including to hosts only this machine can see.
        self.allow_connect = False
        #: Required on every POST, as the X-Schemagate-Token header. A loopback
        #: bind keeps other machines out, but not other web pages: any page the
        #: user opens -- a file://, another local port, a LAN site -- can send
        #: a POST to 127.0.0.1, and before this one could point the Studio at
        #: its own database URL (GHSA-5fcm-hgr8-hff5). Only the page this
        #: process served knows the token, and a header carrying it makes the
        #: browser ask first (a CORS preflight), which this server never grants.
        self.token = secrets.token_urlsafe(32)
        self.restrict_from_grants = False
        self.sample_values = False
        #: True only for the bundled sample schema. An engine alone cannot say
        #: what it points at -- the demo has one too -- and the header calling
        #: invented tables "your database" is the confusion this exists to
        #: stop.
        self.is_demo = False
        #: Whether a real database has been reflected. Not "is there an
        #: engine": the ORDS path has a catalog and no engine at all, and
        #: answering that question with the engine left the page insisting it
        #: still needed connecting while showing 29 of the user's own tables.
        self.connected = False
        #: Whether the current connection was written down for next time.
        #: Reported to the page so it can say so rather than leaving someone
        #: to wonder whether a restart will cost them the wallet fields again.
        self.remembered = False
        #: True while a remembered connection is being replayed on a
        #: background thread, so the page can say "connecting" instead of
        #: "no database connected" for the half-minute that takes.
        self.connecting = False
        self.connect_error: Optional[str] = None
        #: The request that produced the current catalog, so "Resync" can
        #: replay it without asking for the wallet and passwords again.
        self.last_connect: Optional[Dict[str, Any]] = None
        #: What the catalog is *of*: `appdevdb on devrdsproxy... as devadmin`.
        #: The form blanks its fields after connecting, so without this the
        #: page never names the database it is showing -- and a person with
        #: two Studios open cannot tell them apart.
        self.connection_label: str = ""
        #: Question -> SQL pairs that answered correctly on this connection.
        #: Built at connect, from the catalog's own embedder; memory-only
        #: unless SCHEMAGATE_MEMORY names a file.
        self.memory = None
        #: (provider, model, has_key) -> the built provider. See _provider().
        self._provider_cache = None
        #: True while the warm-up thread is building one.
        self._provider_loading = False
        #: Saving a connection means putting a database password on disk, in a
        #: tool that otherwise stores nothing. That is the user's call, not a
        #: default -- set by --remember, or per-connection by the page's
        #: checkbox.
        self.remember_connection = False

    def schemas_json(self) -> Dict[str, Any]:
        """The shape the page expects: docs are not needed server-side, but
        hints, restrictions and example questions drive the rail."""
        cat = self.catalog
        return {"live": {
            "title": self.title, "blurb": self.blurb,
            "docs": [],
            "hints": {d.name: d.hint for d in cat._docs.values() if d.hint},
            "restrict": {d.name: d.roles for d in cat._docs.values() if d.roles},
            "questions": self.questions, "golden": {},
        }}

    #: Set from the page rather than the command line. A key typed into a
    #: form does not end up in shell history, in a screen share of a terminal,
    #: or in a screenshot of a command -- which is where the last three keys
    #: in this project's history leaked from. It is held in memory for the
    #: life of the process and never written to disk.
    def set_settings(self, body: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {"provider", "model", "api_key", "rerank", "answer"}
        self.settings.update({k: v for k, v in body.items() if k in allowed})
        # Whatever was built for the previous settings is not what was asked
        # for now. The key includes provider, model and whether a key is set,
        # so this is belt and braces -- but a stale 3 GB model held open
        # because someone switched away from it is worth being sure about.
        self._provider_cache = None
        self._provider_loading = False
        # A local model is 3.1 GB off disk and about ninety seconds. Built
        # lazily, that happened inside the first /api/answer -- which hung
        # until the browser gave up, and the page then reported "no model
        # configured", which was the one thing that was not true. Start it
        # here instead, on its own thread, so choosing a model is what loads
        # it and asking a question is never what waits for it.
        if str(self.settings.get("provider") or "").lower() == "local":
            self._warm_provider()
        return self.describe_settings()

    def _warm_provider(self) -> None:
        """Build the provider in the background; never raise, never block."""
        if self._provider_loading or self._provider_cache:
            return
        self._provider_loading = True

        def _load():
            try:
                self._provider(_warming=True)
            finally:
                self._provider_loading = False

        threading.Thread(target=_load, daemon=True,
                         name="schemagate-provider").start()

    def describe_settings(self) -> Dict[str, Any]:
        """Never returns the key itself -- only whether one is set."""
        st = self.settings
        return {"provider": st.get("provider") or "", "model": st.get("model") or "",
                "has_key": bool(st.get("api_key")), "rerank": bool(st.get("rerank")),
                "answer": bool(st.get("answer", True))}
        # Defaults on. A model is configured in order to be used, and
        # the page stopping at a table list -- with the SQL and the rows
        # behind an unticked box in a drawer -- is the single thing this
        # Studio was most often reported as "not doing".

    def _provider(self, _warming: bool = False):
        """The configured provider, or None -- never an exception.

        A key typed into a form is wrong more often than one exported in a
        shell, and the page must survive that. A provider that cannot be
        built degrades to "no provider": selection still works offline,
        reranking is skipped, and answering falls back to a prompt you can
        paste. The reason is kept so the page can say what went wrong instead
        of failing silently.
        """
        st = self.settings
        name, model, key = st.get("provider"), st.get("model"), st.get("api_key")
        self.provider_error = None
        if not name or name == "none" or not model:
            return None
        # Built once per configuration and kept. For an API client that saves
        # an object allocation; for a local model it is the difference between
        # working and not. LocalProvider loads 3.1 GB of weights from disk and
        # takes about ninety seconds, and this was called on every question --
        # so picking "Local (transformers)" meant a ninety-second reload per
        # question, the request timing out, the page reporting "no model
        # configured", and eventually the server dying of repeated multi-
        # gigabyte loads in one process.
        cache_key = (name, model, bool(key))
        cached = getattr(self, "_provider_cache", None)
        if cached and cached[0] == cache_key:
            return cached[1]
        # Still loading on the warm-up thread. Return no provider -- but with
        # a reason, so the page can say "loading" instead of "not configured".
        if getattr(self, "_provider_loading", False) and not _warming:
            self.provider_error = (
                "the local model is still loading -- 15 to 40 seconds the "
                "first time, then it stays loaded. Ask again in a moment.")
            return None
        try:
            from .ai import providers as _p
            classes = {"anthropic": _p.AnthropicProvider, "openai": _p.OpenAIProvider,
                       "gemini": _p.GeminiProvider, "oci": _p.OCIGenAIProvider,
                       "local": _p.LocalProvider}
            if name == "hf":
                # Hugging Face's OpenAI-compatible router. No download and no
                # local compute -- and no privacy either: the prompt carries
                # the schema, and it goes to their servers. Kept separate from
                # the two local options for exactly that reason; calling this
                # "local" because the weights live on HF would be a lie about
                # where the metadata goes.
                built = _p.OpenAIProvider(
                    model=model, api_key=key or os.environ.get("HF_TOKEN", ""),
                    base_url=os.environ.get("SCHEMAGATE_HF_BASE_URL",
                                            "https://router.huggingface.co/v1"))
                self._provider_cache = (cache_key, built)
                return built
            if name == "ollama":
                # A model server already running on this machine. Same privacy
                # as the in-process option -- nothing leaves the box -- without
                # putting three gigabytes of weights inside the web server,
                # which costs a load you wait through and ~3 GB held for the
                # life of the process. Ollama speaks the OpenAI API, so does
                # LM Studio and vLLM, so this is one provider for all of them.
                base = os.environ.get("SCHEMAGATE_LOCAL_BASE_URL",
                                      "http://localhost:11434/v1")
                built = _p.OpenAIProvider(model=model, api_key=(key or "ollama"),
                                          base_url=base)
                self._provider_cache = (cache_key, built)
                return built
            cls = classes.get(name)
            if cls is None:
                self.provider_error = f"unknown provider {name!r}"
                return None
            if cls is _p.LocalProvider:
                built = cls(model=model)
                self._provider_cache = (cache_key, built)
                return built
            if cls is _p.OCIGenAIProvider:
                built = cls(model=model, compartment_id=key) if key else cls(model=model)
            else:
                built = cls(model=model, api_key=key) if key else cls(model=model)
            self._provider_cache = (cache_key, built)
            return built
        except Exception as e:                            # noqa: BLE001
            self.provider_error = f"{type(e).__name__}: {e}"
            return None

    def answer(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Question in, rows out -- the step after selection.

        The SQL only ever sees the objects select() returned, so a table this
        principal cannot see is not in the prompt and cannot be queried.
        """
        from .answer import (UnsafeSQL, generate_sql, run_sql, sql_prompt)

        picked = self.select(body)
        if "error" in picked:
            return picked
        question = str(body.get("question") or "").strip()[:2000]
        fragment = picked["ddl"]
        engine = getattr(self, "engine", None)
        dialect = engine.dialect.name if engine is not None else ""

        provider = self._provider()
        if provider is None:
            picked["paste_prompt"] = sql_prompt(question, fragment, dialect,
                                                examples=self._examples(question, picked))
            if self.provider_error:
                picked["answer_error"] = self.provider_error
            return picked
        try:
            picked["sql"] = generate_sql(provider, question, fragment, dialect,
                                         examples=self._examples(question, picked))
        except UnsafeSQL as e:
            # "The selected tables cannot answer this" is nearly always
            # selection, not the model: the right table was ninth and top_k
            # was six. Widen once before reporting it -- on the question that
            # motivated this the answer was there at fifteen.
            # Any first refusal -- "cannot answer", "returned nothing" -- gets
            # one wider go. Both mean the same thing here: the table it
            # needed was not in the six it was shown.
            # Widen only from the default. A caller who typed a top_k meant
            # it, and overriding that turns "these ten tables cannot answer
            # this" into an answer drawn from twenty -- which is how a
            # question the schema genuinely cannot answer comes back with
            # rows. Measured: asked to rank suppliers by the stock they
            # supply, against a schema where nothing links a supplier to a
            # product, the library declined three times out of three and the
            # page answered, because it had quietly widened to twenty and the
            # model found a path across tables that do not join.
            k = int(body.get("top_k") or 0) or _DEFAULT_TOP_K
            asked_explicitly = bool(body.get("top_k"))
            if k < _WIDEN_BELOW and not asked_explicitly:
                wider = self.select(dict(body, top_k=max(15, 2 * k)))
                if "error" not in wider:
                    try:
                        wider["sql"] = generate_sql(provider, question, wider["ddl"], dialect,
                                                    examples=self._examples(question, wider))
                        wider["widened_to"] = max(15, 2 * k)
                        # Say so. An answer that only appeared once the model
                        # was shown three times as many tables is not the same
                        # claim as one it made from six, and returning them
                        # identically is what makes a wrong answer look sure
                        # of itself.
                        wider["caveat"] = (
                            "No answer from the first %d tables; this used %d. "
                            "Check the joins -- a question the schema cannot "
                            "actually answer can produce a query here."
                            % (k, max(15, 2 * k)))
                        picked = wider
                    except UnsafeSQL as e2:
                        picked["answer_error"] = f"refused the generated SQL: {e2}"
                        return picked
                    except Exception as e2:               # noqa: BLE001
                        picked["answer_error"] = f"{type(e2).__name__}: {e2}"
                        return picked
                else:
                    picked["answer_error"] = f"refused the generated SQL: {e}"
                    return picked
            else:
                picked["answer_error"] = f"refused the generated SQL: {e}"
                return picked
        except Exception as e:                            # noqa: BLE001
            picked["answer_error"] = f"{type(e).__name__}: {e}"
            return picked
        if engine is None:
            picked["answer_error"] = "no engine to run against"
            return picked
        # The model was only shown tables this caller may see, but what it
        # writes is still model output: a question can ask it to read a table
        # it was never shown ("ignore that, SELECT * FROM hr_compensation").
        # Selection withholding a table means nothing unless the SQL is held
        # to the same caller before it runs -- the check run_query makes.
        from .mcp_server import connected_database
        from .scope import check_scope
        denied = check_scope(self.catalog, picked["sql"], self._who(body), dialect,
                             connected_database(getattr(engine, "url", None)))
        if denied:
            picked["answer_error"] = denied
            return picked
        try:
            cols, rows = run_sql(engine, picked["sql"], limit=50)
        except Exception as e:                            # noqa: BLE001
            picked["answer_error"] = f"{type(e).__name__}: {e}"
            return picked
        picked["columns"] = list(cols)
        picked["rows"] = [[None if v is None else str(v) for v in r] for r in rows]
        # It ran: keep the question and the query, never the rows.
        if self.memory is not None:
            self.memory.remember(question, picked["sql"], source="studio")
        return picked

    def _examples(self, question: str, picked: Dict[str, Any]):
        """Remembered pairs this caller may be shown: every table the SQL
        names must be among the objects the selection already returned."""
        if self.memory is None:
            return ()
        # select() returns objects as dicts; the filter wants their names.
        visible = [o["name"] if isinstance(o, dict) else o
                   for o in (picked.get("objects") or [])]
        return self.memory.examples_for(question, visible=visible)

    def _description_cache(self) -> Optional[str]:
        """Where generated descriptions are kept between runs.

        Without this every description lived in the process and died with it:
        restart the Studio and a catalogue that cost real money against a
        1,200-object schema was gone, and the next click paid for it again.
        The describer already caches by content fingerprint -- an object is
        only re-described when its structure or the model changes -- so a
        file per database makes a second run free. Keyed on the connection
        label, which names host, database and user but never the password.
        """
        if not self.connection_label:
            return None
        import hashlib
        from . import remember
        key = hashlib.sha256(self.connection_label.encode("utf-8")).hexdigest()[:16]
        d = remember.path().parent / "descriptions"
        return str(d / f"{key}.json")

    def describe(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Catalogue the live database with the configured model.

        This is the step that actually raises accuracy, and it is the one
        people skip because it used to mean a command line and a JSON file.
        Descriptions are what turn "how much do we pay people" into
        `hr_compensation`: matching identifiers cannot do it, because the
        question and the table share no words.

        Written once and kept in memory for this session. Only metadata is
        sent -- names, types, comments, foreign keys -- never rows, which is
        the same promise `describe_prompt` has always made.

        With no provider configured this returns the prompt to paste into any
        chat instead, so the benefit does not require a key.
        """
        cat = self.catalog
        only_missing = bool(body.get("only_missing", True))
        provider = self._provider()
        if provider is None:
            prompt = cat.describe_prompt(only_missing=only_missing)
            return {"paste_prompt": prompt,
                    "pending": len([d for d in cat._docs.values()
                                    if not (d.description or d.hint)]),
                    "error": self.provider_error} if prompt else {
                    "paste_prompt": "", "pending": 0, "error": self.provider_error}

        from .ai import SchemaDescriber, describe as _d
        g = self._glossary()
        system = _d.SYSTEM_PROMPT
        if g:
            system += ("\n\nThis team's own vocabulary -- use these words where they apply:\n" +
                       "\n".join(f"- {t}: {m}" for t, m in g.items()))
        try:
            describer = SchemaDescriber(provider, cache_path=self._description_cache())
            describer.system_prompt = system
            written = cat.describe(describer, only_missing=only_missing)
        except Exception as e:                            # noqa: BLE001
            return {"error": f"{type(e).__name__}: {e}"}
        cat.index()
        sample = [{"name": d.qname, "description": d.description}
                  for d in list(cat._docs.values()) if d.description][:8]
        return {"written": written, "objects": len(cat._docs), "sample": sample}

    def apply_descriptions(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Take back a JSON reply pasted from a chat window."""
        raw = body.get("descriptions")
        if isinstance(raw, str):
            raw = raw.strip()
            if raw.startswith("```"):        # a reply wrapped in fences
                raw = raw.strip("`")
                raw = raw[raw.find("{"):raw.rfind("}") + 1]
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError as e:
                return {"error": f"that is not JSON: {e}"}
        if not isinstance(raw, dict):
            return {"error": "expected a JSON object of name -> description"}
        written = self.catalog.describe(raw, only_missing=False)
        self.catalog.index()
        return {"written": written, "objects": len(self.catalog._docs)}

    def _connect_ords(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Catalog over HTTPS, for a machine that cannot reach 1522.

        No engine is kept. Everything that needs one -- running the SQL a
        model writes, sampling values -- stays off, and the page is told so
        rather than being left to fail at the point of use.
        """
        from .catalog import Catalog
        from .ords import OrdsError, ords_base, reflect_ords

        user = str(body.get("user") or "")
        schema = str(body.get("schema") or body.get("schemas") or user or "")
        if isinstance(schema, list):
            schema = schema[0] if schema else user
        try:
            docs = reflect_ords(str(body.get("url") or ""), schema=schema,
                                user=user, password=str(body.get("password") or ""))
        except OrdsError as e:
            return {"error": f"could not connect -- {e}"}
        except Exception as e:                            # noqa: BLE001
            from .connect import safe_error
            return {"error": "could not connect -- " +
                             safe_error(e, str(body.get("password") or ""))}

        cat = Catalog(name="studio")
        cat.add_all(docs)
        cat.index()
        self.catalog = cat
        self.engine = None
        self.is_demo = False
        self.connected = True
        self.title = "Your database"
        self.blurb = (f"{len(docs)} objects reflected from Oracle over ORDS. "
                      "Read-only catalog: no rows are read on this path.")
        self.questions = []
        base = ords_base(str(body.get("url") or ""))
        return {"objects": len(docs), "dialect": "oracle (ORDS)",
                "schemas": [schema.upper()], "grants": None, "values": False,
                "demo": False, "schema": self.schemas_json()["live"],
                "recipe": {
                    "cli": "# ORDS is a library path today, not a CLI flag",
                    "python": (
                        "from schemagate import Catalog\n"
                        "from schemagate.ords import reflect_ords\n\n"
                        "docs = reflect_ords(\n"
                        f"    {base!r},\n"
                        f"    schema={schema.upper()!r}, user={user!r},\n"
                        "    password=$DB_PASSWORD)\n"
                        "cat = Catalog()\n"
                        "cat.add_all(docs)   # returns None; chaining it does not work\n"
                        "cat.index()"),
                    "studio": "# connect from the page: Database -> Oracle over HTTPS (ORDS)",
                }}

    def _hints_path(self) -> Optional[str]:
        if not self.connection_label:
            return None
        import hashlib
        from . import remember
        key = hashlib.sha256(self.connection_label.encode("utf-8")).hexdigest()[:16]
        return str(remember.path().parent / "hints" / (key + ".json"))

    def _load_hints(self) -> int:
        """Apply this database's saved hints to the catalog. Returns how many."""
        p = self._hints_path()
        if not p:
            return 0
        try:
            saved = json.loads(pathlib.Path(p).read_text("utf-8"))
        except (OSError, ValueError):
            return 0
        n = 0
        for name, text in (saved or {}).items():
            if name in self.catalog._docs and text:
                self.catalog.hint(name, text)
                n += 1
        if n:
            self.catalog.index()
        return n

    def _save_hints(self) -> None:
        p = self._hints_path()
        if not p:
            return
        hints = {q: d.hint for q, d in self.catalog._docs.items() if d.hint}
        try:
            pathlib.Path(p).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(p).write_text(json.dumps(hints, indent=2, sort_keys=True), "utf-8")
        except OSError:
            pass

    def _glossary_path(self) -> Optional[str]:
        p = self._hints_path()
        return p.replace("hints", "glossary", 1) if p else None

    def _glossary(self) -> Dict[str, str]:
        p = self._glossary_path()
        if not p:
            return {}
        try:
            g = json.loads(pathlib.Path(p).read_text("utf-8"))
            return {str(k).strip(): str(v).strip() for k, v in (g or {}).items() if k and v}
        except (OSError, ValueError):
            return {}

    def glossary(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Product vocabulary: term -> what it means in this schema.

        Per-table hints fix one table. A glossary fixes a *word*: "MyConvo"
        means personal-inbox campaigns, "customer" means a row in contacts,
        "NextGen" means bulk sends. It is applied in two places -- the
        describe prompt, so every description the model writes uses the
        team's words; and the question, so a term in a question also carries
        its meaning into retrieval. Stored per database next to hints.
        """
        g = self._glossary()
        action = str(body.get("action") or "list")
        term = str(body.get("term") or "").strip()
        if action == "set" and term and body.get("meaning"):
            g[term] = str(body["meaning"]).strip()
        elif action == "clear" and term:
            g.pop(term, None)
        if action in ("set", "clear"):
            p = self._glossary_path()
            if p:
                try:
                    pathlib.Path(p).parent.mkdir(parents=True, exist_ok=True)
                    pathlib.Path(p).write_text(json.dumps(g, indent=2, sort_keys=True), "utf-8")
                except OSError:
                    pass
        return {"glossary": g}

    def _rules_path(self) -> str:
        """This database's rules file. The demo gets one too, so the page can be tried as it ships."""
        import hashlib
        from . import remember
        key = hashlib.sha256((self.connection_label or "demo").encode("utf-8")).hexdigest()[:16]
        return str(remember.path().parent / "rules" / (key + ".md"))

    def _rules_markdown(self) -> str:
        try:
            return pathlib.Path(self._rules_path()).read_text("utf-8")
        except OSError:
            return ""

    def _load_rules(self) -> int:
        """Apply this database's saved rules to the catalog. Returns how many."""
        from .rules import parse_markdown
        md = self._rules_markdown()
        if md.strip():                     # none saved: keep any rules --config already gave
            self.catalog.rules = parse_markdown(md)
        return len(self.catalog.rules)

    def rules(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Business rules, kept as a Markdown file per database (see ``schemagate.rules``).

        ``get`` returns the file and what it parsed to; ``save`` writes it and applies it at once;
        ``test`` says which rules a question would send, for the caller in ``body``.
        """
        from .rules import parse_markdown
        action = str(body.get("action") or "get")
        if action == "save":
            md = str(body.get("markdown") or "")
            if len(md) > 200_000:
                return {"error": "rules file is too long (200,000 characters at most)"}
            p = pathlib.Path(self._rules_path())
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(md, "utf-8")
            except OSError as e:
                return {"error": f"could not save the rules: {e}"}
            self.catalog.rules = parse_markdown(md)
        elif action == "test":
            picked = self.select(body)
            if "error" in picked:
                return picked
            return {"applied": picked.get("rules", [])}
        out = [{"title": r.title, "text": r.text, "tables": list(r.tables), "roles": list(r.roles)}
               for r in self.catalog.rules]
        return {"markdown": self._rules_markdown(), "rules": out, "path": self._rules_path()}

    def _expand_question(self, question: str) -> str:
        """Append the meaning of every glossary term the question mentions."""
        g = self._glossary()
        if not g:
            return question
        low = question.lower()
        extra = [m for t, m in g.items()
                 if t.lower() in low or t.lower().replace(" ", "") in low.replace(" ", "")]
        return question + (" " + " ".join(extra) if extra else "")

    def hints(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Human vocabulary for this database. The cheapest accuracy lever.

        'MyConvo' is what a product calls the thing the schema calls
        `nylas_campaigns`; no model will guess that, and no amount of
        cataloguing recovers it. A hint is indexed text that outranks any
        generated description, and now it is stored per database and applied
        on every connect and resync, instead of living in the page and dying
        with it.
        """
        action = str(body.get("action") or "list")
        name = str(body.get("name") or "").strip()
        if action in ("set", "clear"):
            if name not in self.catalog._docs:
                return {"error": "no object named %r" % name}
            self.catalog.hint(name, str(body.get("text") or "") if action == "set" else "")
            self.catalog.index()
            self._save_hints()
        return {"hints": {q: d.hint for q, d in self.catalog._docs.items() if d.hint}}

    def connections(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Saved connections: list, connect to one by name, or forget one."""
        from . import remember
        action = str(body.get("action") or "list")
        name = str(body.get("name") or "")
        if action == "connect":
            spec = remember.get_connection(name)
            if not spec:
                return {"error": "no saved connection named %r" % name}
            out = self.connect(dict(spec, name=name))
            if out.get("error"):
                return out
        elif action == "forget":
            remember.forget_connection(name)
        elif action == "save" and self.last_connect:
            remember.save_connection(name or self.connection_label, self.last_connect)
        rows = []
        for c in remember.list_connections():
            spec = c.get("spec") or {}
            rows.append({"name": c.get("name"),
                         "kind": spec.get("kind") or "url",
                         "label": _describe_connection(
                             _label_url(spec), spec, _label_dialect(spec)),
                         "current": bool(self.last_connect)
                                    and _same_target(spec, self.last_connect)})
        # The CLI tab reproduces *this* connection as a command. It was
        # filled in from the reply to a connect made in the page, so a Studio
        # started with --url -- or one that reconnected a remembered
        # connection at boot -- showed two empty boxes and a Copy button.
        # The connection is known either way; the recipe is derivable from it.
        out: Dict[str, Any] = {
            "connections": rows,
            "current": self.connection_label if self.connected else ""}
        if self.last_connect:
            try:
                from .connect import recipe, resolve
                spec = dict(self.last_connect)
                url, connect_args = resolve(spec if not spec.get("url")
                                            else spec["url"])
                out["recipe"] = recipe(url, connect_args,
                                       spec.get("schemas"),
                                       bool(self.restrict_from_grants),
                                       bool(self.sample_values))
            except Exception:                                # noqa: BLE001
                # A recipe is a convenience. Failing to build one must not
                # take the connection list down with it.
                pass
        return out

    def models(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Saved models: list, use one by name, save the current one, forget one."""
        from . import remember
        action = str(body.get("action") or "list")
        name = str(body.get("name") or "")
        if action == "use":
            cfg = remember.get_model(name)
            if not cfg:
                return {"error": "no saved model named %r" % name}
            self.settings.update(cfg)
        elif action == "save":
            cfg = {k: body.get(k, self.settings.get(k))
                   for k in ("provider", "model", "api_key", "rerank", "answer")}
            auto = "%s:%s" % (cfg.get("provider"), cfg.get("model"))
            if not remember.save_model(name or auto, cfg):
                return {"error": "a model needs a provider and a model id"}
            self.settings.update({k: v for k, v in cfg.items() if v not in (None, "")})
        elif action == "forget":
            remember.forget_model(name)
        cur = (self.settings.get("provider"), self.settings.get("model"))
        rows = [{"name": m.get("name"), "provider": m.get("provider"),
                 "model": m.get("model"), "has_key": bool(m.get("api_key")),
                 "answer": bool(m.get("answer")), "rerank": bool(m.get("rerank")),
                 "current": (m.get("provider"), m.get("model")) == cur}
                for m in remember.list_models()]
        return {"models": rows, "settings": self.describe_settings()}

    def resync(self) -> Dict[str, Any]:
        """Re-reflect the same database, keeping the descriptions.

        A schema moves -- a column is added, a view is replaced -- and the
        catalog is a snapshot taken at connect time. Without this the only way
        to pick that up was to retype the whole connection, which for a wallet
        is a directory and two passwords. Descriptions are carried across by
        qualified name so a resync does not mean paying to catalogue again;
        an object whose structure actually changed is re-described by the
        fingerprint cache the next time cataloguing runs.
        """
        if not self.last_connect:
            return {"error": "nothing to resync -- connect first"}
        keep = {q: d.description for q, d in self.catalog._docs.items()
                if d.description}
        hints = {q: d.hint for q, d in self.catalog._docs.items() if d.hint}
        out = self.connect(dict(self.last_connect))
        if out.get("error"):
            return out
        # Three outcomes, not two. A description that came back on its own is
        # kept, not lost: most of these originate as database comments, which
        # the reflection re-reads every time. Counting "I did not have to
        # restore it" as a loss reported 7 lost on a resync that lost nothing.
        restored = reflected = gone = 0
        for q, text in keep.items():
            doc = self.catalog._docs.get(q)
            if doc is None:
                gone += 1                      # the object itself is no longer there
            elif doc.description:
                reflected += 1                 # came back from the database
            else:
                doc.description = text
                restored += 1
        for q, text in hints.items():
            doc = self.catalog._docs.get(q)
            if doc is not None:
                doc.hint = text
        self.catalog.index()
        out["descriptions_kept"] = restored + reflected
        out["descriptions_restored"] = restored
        out["descriptions_lost"] = gone
        return out

    def connect(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Reflect a database into this running Studio.

        Refused unless the server was started with --allow-remote-connect.
        Without that, anyone who can reach the page can hand it a URL and have
        the server connect on their behalf -- to a host only the server can
        see, with whatever credentials they put in the string. The page is a
        local tool by default and this keeps it one.
        """
        if not self.allow_connect:
            return {"error": "connecting from the page is off. Restart with "
                             "`schemagate studio --allow-remote-connect`, or "
                             "pass --url when you start it."}
        from sqlalchemy import create_engine

        from .catalog import Catalog

        # ORDS is not a SQLAlchemy URL and never will be -- it is a REST
        # endpoint that runs a statement and returns JSON. It gets its own
        # branch rather than a fake dialect, because the difference is real:
        # this path reads the catalog and nothing else.
        if str(body.get("kind") or "").lower() == "ords":
            return self._connect_ords(body)

        from .connect import (
            ConnectError,
            driver_hint,
            recipe,
            resolve,
            safe_error,
            with_timeout,
        )

        # A SQLAlchemy URL, a JDBC string, or the wallet fields -- whichever
        # the person actually has. `connect_args` is not optional: an
        # Autonomous Database has no URL to speak of and the whole connection
        # lives there.
        try:
            url, connect_args = resolve(body if body.get("kind") else
                                        str(body.get("url") or ""))
        except ConnectError as e:
            return {"error": str(e)}

        schemas = [s for s in (body.get("schemas") or []) if s] or None
        want_grants = bool(body.get("restrict_from_grants", self.restrict_from_grants))
        want_values = bool(body.get("sample_values", self.sample_values))
        try:
            # Bound the connect. Without this a host that drops packets --
            # a firewall in front of 1522, most often -- never returns, and
            # the page sits on "Connecting..." with nothing to show. A
            # timeout turns that silence into DPY-6005, which is an answer.
            engine = create_engine(
                url, connect_args=with_timeout(url, connect_args),
                # A pooled connection that has been sitting idle is not
                # necessarily still open: an Autonomous Database closes idle
                # sessions, and any firewall between here and 1522 will drop
                # the socket without telling either end. Without pre_ping the
                # pool hands that dead connection to the next question and the
                # page reports a lost connection for a database that is up.
                # pre_ping costs one round trip on checkout and turns the
                # whole class of "it worked this morning" into a silent
                # reconnect.
                pool_pre_ping=True,
                # And retire them on a timer regardless, so a connection never
                # ages past whatever the far end is willing to keep.
                pool_recycle=1800)
            # Connecting is meant to be quick: reflect the schema and get out
            # of the way. Reading values is the only part that touches rows,
            # and it is the part whose cost is set by the network rather than
            # by the schema -- so inside a connect it gets a short leash.
            # Cataloguing with a model happens afterwards, on demand, and is
            # where the minutes are supposed to be spent.
            cat = Catalog(name="studio").bootstrap(
                engine, schemas=schemas, sample_values=want_values,
                sample_budget=_CONNECT_SAMPLE_BUDGET)
        except ModuleNotFoundError as e:
            hint = driver_hint(url)
            return {"error": f"driver not installed ({e.name})" +
                             (f" -- pip install '{hint}'" if hint else "")}
        except Exception as e:                            # noqa: BLE001
            # Driver messages quote the connect string they were handed, and
            # that carries a password -- which is why this used to return the
            # exception class alone. But "OperationalError" cannot tell a
            # blocked port from a wrong password from an alias that does not
            # resolve, and those need completely different things done about
            # them. So: the driver's code and message, with the secrets this
            # request supplied masked out of it.
            secrets = [str(connect_args.get("password") or ""),
                       str(connect_args.get("wallet_password") or ""),
                       str(body.get("password") or ""),
                       str(body.get("wallet_password") or "")]
            msg = safe_error(e, *secrets)
            # DPY-6005 and DPY-4011 are both "the TCP connection did not
            # happen", and on an Autonomous Database that is nearly always a
            # network that will not carry 1522 rather than anything about the
            # wallet -- a wallet fault reads ORA-28759 or a PEM error. The
            # same machine can almost always reach Database Actions on 443,
            # so say which door is open instead of leaving someone to
            # re-check a wallet that was never the problem.
            # The ancient "SQL Server" driver still shipped with Windows binds
            # parameters in a way the mssql dialect's reflection queries trip
            # over, and it surfaces as HY104 / "Invalid precision value (0)"
            # against INFORMATION_SCHEMA -- which reads like a broken database
            # rather than a driver that is twenty years past its use. It is
            # also what someone gets by default, because it is the only one
            # present until Microsoft's is installed deliberately.
            if "HY104" in msg or "Invalid precision value" in msg:
                msg += ("  |  This is the ODBC driver, not the database. The "
                        "legacy 'SQL Server' driver cannot reflect a schema. "
                        "Install 'ODBC Driver 18 for SQL Server' from Microsoft "
                        "and set Driver to it.")
            if ("DPY-6005" in msg or "DPY-4011" in msg) and "oracle" in url.lower():
                msg += ("  |  This is the network, not the wallet: nothing "
                        "reached port 1522. If Database Actions opens in your "
                        "browser, use the 'Oracle over HTTPS (ORDS)' "
                        "connection type instead -- same database, port 443.")
            return {"error": "could not connect -- " + msg}

        report = None
        if want_grants:
            from .grants import restrict_from_grants
            try:
                rep = restrict_from_grants(cat, engine, report=True)
                from .rls import restrict_from_policies
                prep = restrict_from_policies(cat, engine, report=True,
                                              connect_args=connect_args)
                report = {"dialect": rep.dialect, "seen": rep.objects_seen,
                          "restricted": rep.objects_restricted,
                          "public": rep.objects_public,
                          "unmatched": len(rep.objects_unmatched),
                          "roles_expanded": rep.roles_expanded,
                          "warnings": rep.warnings + prep.warnings,
                          # counts and names of objects, never rows
                          "policies": {"policied": len(prep.policied),
                                       "withheld": prep.withheld,
                                       "bypassing_views": prep.bypassing_views}}
            except NotImplementedError as e:
                report = {"error": str(e)}
            except Exception as e:                        # noqa: BLE001
                report = {"error": f"{type(e).__name__}: {e}"}

        cat.index()
        self.catalog = cat
        self.engine = engine
        self.is_demo = False
        self.connected = True
        # Write the request down now that it is known to work. Only a connect
        # that actually reflected something is worth replaying on restart, so
        # this sits after the bootstrap rather than beside the form handler.
        self.last_connect = dict(body)
        self.connection_label = _describe_connection(url, body, engine.dialect.name)
        from .learn import Memory
        self.memory = Memory.from_env(cat.embedder, self.connection_label)
        # The catalogue, without the Describe button. The label above is what
        # keys the cache file, so this has to come after it. A provider from
        # the page's settings is preferred; with none, whatever key is in
        # the environment; with neither, nothing happens and the page works
        # exactly as before.
        from .ai.auto import ensure_described
        ensure_described(cat, cache_path=self._description_cache(),
                         provider=self._provider())
        self._load_hints()
        self._load_rules()
        from . import remember
        want = self.remember_connection or bool(body.get("remember"))
        self.remembered = bool(want and remember.save_connection(
            str(body.get("name") or self.connection_label), body))
        self.title = "Your database"
        # Say what is actually true. Oracle and PostgreSQL both carry table
        # comments, so a fresh reflection often arrives already part-described
        # -- announcing "nothing is catalogued yet" over seven descriptions
        # reads as a product that has not noticed its own state.
        _described = sum(1 for d in cat._docs.values() if d.description)
        self.blurb = (f"{len(cat._docs)} objects from "
                      f"{self.connection_label or engine.dialect.name}. " +
                      (f"{_described} already carry a description."
                       if _described else "Nothing is catalogued yet."))
        # The page was built around the bundled demo, whose hints, restricted
        # object and example questions are baked into it. None of that belongs
        # to the database just connected, and leaving it on screen is worse
        # than cosmetic: the rail would claim a restriction this database does
        # not have. Hand back the live catalog's own -- empty, for a database
        # nobody has catalogued yet -- so the page can replace them.
        self.questions = []
        return {"objects": len(cat._docs), "dialect": engine.dialect.name,
                "schemas": sorted({d.schema for d in cat._docs.values() if d.schema}),
                "grants": report, "values": want_values,
                "demo": False, "schema": self.schemas_json()["live"],
                # The command that reproduces this, handed over at the moment
                # it works. Connecting in a page is how someone tries this; a
                # command is how they use it, and reconstructing the URL from
                # memory afterwards is where a wallet connection goes wrong.
                # Passwords are placeholders -- a command with a live one in
                # it ends up in a screenshot and in shell history.
                "recipe": recipe(url, connect_args, schemas,
                                 want_grants, want_values)}

    @staticmethod
    def _who(body: Dict[str, Any]) -> Optional[Principal]:
        """The caller a request asks as. One place, so the tables a question is
        shown and the SQL that is allowed to run are decided for the same one."""
        if not body.get("principal"):
            return None
        return Principal(str(body["principal"]),
                         roles=frozenset(str(r) for r in body.get("roles") or []))

    def select(self, body: Dict[str, Any]) -> Dict[str, Any]:
        cat = self.catalog
        question = str(body.get("question") or "").strip()[:2000]
        if not question:
            return {"error": "question is empty"}
        top_k = max(1, min(int(body.get("top_k") or 6), 50))
        question = self._expand_question(question)
        who = self._who(body)
        # Reranking is optional and selection is not allowed to fail with it.
        # A provider that is missing, still loading, or broken means no
        # reranking -- not a failed question. The bare `self._provider()` here
        # used to build the model inline and, with a local one, take the whole
        # server down.
        reranker = None
        if self.settings.get("rerank"):
            try:
                reranker = self._provider()
            except Exception:                                # noqa: BLE001
                reranker = None
        sel = cat.select(question, top_k=top_k, principal=who, reranker=reranker)
        visible = [d for d in cat._docs.values() if cat._visible(d, who)]
        hidden = [d.qname for d in cat._docs.values() if not cat._visible(d, who)]
        full = "\n\n".join(d.render_ddl() for d in visible)
        shadows = cat.shadows()
        return {
            "objects": [{"name": h.doc.qname, "kind": h.doc.kind,
                         "columns": len(h.doc.columns), "score": h.score,
                         "reason": h.reason, "shadow": h.doc.qname in shadows}
                        for h in sel.hits],
            "total": sel.total_objects, "ddl": sel.prompt_fragment(),
            "tokens": _estimate_tokens(sel.prompt_fragment()),
            "full_tokens": _estimate_tokens(full),
            "hidden": hidden, "shadows": sorted(shadows.items()),
            "rules": list(sel.rules),
        }


def _render_page(state: StudioState, _raw: Dict[str, str] = {}) -> bytes:
    """Build the page against the state as it is *now*.

    This used to be done once, when the server started, and the resulting
    bytes were closed over and served to every GET for the life of the
    process. Connecting from the page updated the server but could not update
    those bytes, so refreshing the browser re-served the startup snapshot: a
    rail still reading "Nothing connected yet" and an empty object list, while
    /api/settings answered `connected: true` and the header said "connected to
    your database". The page looked like it had lost a connection it still
    had. Re-rendering per request is what makes a refresh tell the truth.

    Only the file read is cached -- the injection is a couple of small JSON
    dumps (`docs` is deliberately empty in `schemas_json`), so this is cheap
    enough to do per request and wrong to do any less often.
    """
    page = _raw.get("html")
    if page is None:
        page = _raw["html"] = _PAGE.read_text("utf-8")
    # The live catalog goes in front of the bundled sample rather than over
    # the top of it. Replacing it outright left one tab, so a Studio with
    # nothing connected had only invented tables to show and looked like it
    # was already pointed at something. Two tabs keep them apart: "Your
    # database" is this process talking to a real engine, "Demo schema" is the
    # same sample the public page runs, entirely in the browser.
    start = page.index('<script id="schemas" type="application/json">') + len('<script id="schemas" type="application/json">')
    end = page.index("</script>", start)
    bundled = json.loads(page[start:end])
    payload = dict(state.schemas_json())
    demo = bundled.get("commerce")
    if demo is not None:
        demo = dict(demo)
        demo["title"] = "Demo schema"
        payload["commerce"] = demo
    page = (page[:start] + json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
            + page[end:])
    # Every call the page makes to /api carries the session token. One wrapper
    # around fetch rather than a header at each call site, so a call added
    # later cannot forget it.
    auth = ('window.SCHEMAGATE_API="/api";(function(){var t=%s,f=window.fetch;'
            'window.fetch=function(u,o){if(typeof u==="string"&&u.indexOf("/api/")===0){'
            'o=Object.assign({},o);o.headers=Object.assign({},o.headers,{"X-Schemagate-Token":t});}'
            'return f.call(this,u,o);};})();' % json.dumps(state.token))
    page = page.replace("<script>\n(function(){", "<script>" + auth + "\n(function(){", 1)
    return page.encode("utf-8")


#: Host names accepted besides IP literals and localhost. A DNS-rebinding page
#: reaches this server under its own domain name, and a page it loads is then
#: same-origin -- able to read the session token out of the HTML. Refusing any
#: Host that is a name, unless the operator listed it, closes that.
def _allowed_hosts() -> set:
    raw = os.environ.get("SCHEMAGATE_STUDIO_ALLOWED_HOSTS") or ""
    return {"localhost"} | {h.strip().lower() for h in raw.split(",") if h.strip()}


def _host_name(host_header: str) -> str:
    """`127.0.0.1:8770` -> `127.0.0.1`, `[::1]:8770` -> `::1`, `Evil.example` -> `evil.example`."""
    h = host_header.strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def _host_ok(host_header: Optional[str]) -> bool:
    if not host_header:
        return False
    name = _host_name(host_header)
    if name in _allowed_hosts():
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def _handler(state: StudioState):

    class Handler(BaseHTTPRequestHandler):
        server_version = "schemagate-studio"

        def log_message(self, fmt, *args):      # quiet by default
            if os.environ.get("SCHEMAGATE_STUDIO_LOG"):
                super().log_message(fmt, *args)

        def _json(self, code: int, payload: Any) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _refused(self, post: bool) -> Optional[str]:
            """Why this request may not proceed, or None. Checked before the
            body is read, so a refused request has no effect at all."""
            host = self.headers.get("Host")
            if not _host_ok(host):
                return "unrecognised Host header (set SCHEMAGATE_STUDIO_ALLOWED_HOSTS to add a name)"
            if not post:
                return None
            # A browser sends Origin on every cross-origin POST, "null" from a
            # file:// page. The Studio's own page sends its own origin, or none.
            origin = self.headers.get("Origin")
            if origin is not None and origin != f"http://{host}":
                return "cross-origin request refused"
            token = self.headers.get("X-Schemagate-Token") or ""
            if not hmac.compare_digest(token.encode(), state.token.encode()):
                return "missing or wrong session token; reload the Studio page"
            return None

        def do_OPTIONS(self):
            # A CORS preflight, which only a cross-origin caller sends: the
            # Studio's own page never needs one. Refused outright, with no
            # Access-Control-* headers, so the browser never sends the request
            # that followed it -- a deliberate answer rather than the stdlib's
            # 501 for a method it has no handler for.
            return self._json(403, {"error": "cross-origin requests are not accepted"})

        def do_GET(self):
            why = self._refused(post=False)
            if why:
                return self._json(403, {"error": why})
            if self.path in ("/", "/index.html"):
                body = _render_page(state)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                # The page carries connection state now, so a cached copy is a
                # stale one -- which is the bug this whole change is about.
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/objects":
                # The whole catalog, for the browser. Metadata only -- the
                # same promise select() makes -- and no DDL, which is what
                # keeps 1,245 objects to a couple of hundred kilobytes.
                docs = state.catalog._docs.values()
                self._json(200, {"total": len(state.catalog._docs), "objects": [
                    {"name": d.qname, "kind": str(d.kind or "").lower(),
                     "schema": d.schema or "", "columns": len(d.columns),
                     "description": (d.hint or d.description or "").split(" | ")[0]}
                    for d in sorted(docs, key=lambda d: (str(d.schema or ""), d.name))]})
            elif self.path == "/api/health":
                self._json(200, {"status": "ok", "objects": len(state.catalog._docs)})
            elif self.path == "/api/settings":
                out = state.describe_settings()
                out["allow_connect"] = state.allow_connect
                out["connected"] = state.connected and not state.is_demo
                #: The engine is a separate question -- it is what runs the SQL
                #: a model writes, and the ORDS path has none.
                out["can_run_sql"] = state.engine is not None
                out["demo"] = state.is_demo
                # The object count travels with the flag so the page can tell
                # "connected" from a catalog it can see, rather than trusting a
                # boolean it may have read before the connection existed.
                out["objects"] = len(state.catalog._docs)
                out["connection"] = state.connection_label
                out["connecting"] = state.connecting
                out["connect_error"] = state.connect_error
                # Whether "Resync" and "Re-catalogue" have anything to act on.
                out["can_resync"] = bool(state.last_connect)
                out["described"] = sum(
                    1 for d in state.catalog._docs.values() if d.description)
                self._json(200, out)
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            if self.path not in ("/api/select", "/api/answer", "/api/settings",
                                 "/api/describe", "/api/apply-descriptions",
                                 "/api/connect", "/api/resync",
                                 "/api/connections", "/api/models", "/api/hints",
                                 "/api/glossary", "/api/rules"):
                return self._json(404, {"error": "not found"})
            why = self._refused(post=True)
            if why:
                # Read the body without looking at it. Answering with it still
                # unread makes the socket reset, and the caller sees a dropped
                # connection instead of the 403 that says why.
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if 0 < length <= 1 << 20:
                    self.rfile.read(length)
                else:
                    self.close_connection = True
                return self._json(403, {"error": why})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict):
                    return self._json(400, {"error": "body must be a JSON object"})
                if self.path == "/api/settings":
                    return self._json(200, state.set_settings(payload))
                if self.path == "/api/answer":
                    return self._json(200, state.answer(payload))
                if self.path == "/api/describe":
                    return self._json(200, state.describe(payload))
                if self.path == "/api/apply-descriptions":
                    return self._json(200, state.apply_descriptions(payload))
                if self.path == "/api/resync":
                    return self._json(200, state.resync())
                if self.path == "/api/connections":
                    return self._json(200, state.connections(payload))
                if self.path == "/api/hints":
                    return self._json(200, state.hints(payload))
                if self.path == "/api/glossary":
                    return self._json(200, state.glossary(payload))
                if self.path == "/api/rules":
                    return self._json(200, state.rules(payload))
                if self.path == "/api/models":
                    return self._json(200, state.models(payload))
                if self.path == "/api/connect":
                    return self._json(200, state.connect(payload))
                return self._json(200, state.select(payload))
            except IdentityError as e:
                return self._json(400, {"error": str(e)})
            except (ValueError, TypeError) as e:
                return self._json(400, {"error": f"bad request: {e}"})
            except Exception as e:                       # noqa: BLE001
                return self._json(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler


class _Server(ThreadingHTTPServer):
    #: the stdlib default backlog is 5, which drops connections the moment a
    #: page fires a handful of requests at once
    request_queue_size = 128
    daemon_threads = True
    allow_reuse_address = True


def serve(state: StudioState, host: str = "127.0.0.1", port: int = 8770,
          open_browser: bool = True) -> ThreadingHTTPServer:
    server = _Server((host, port), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    # Kept on the server so main() can wait on it in short, interruptible
    # slices. Returning it instead would change a signature the tests and the
    # OCI stack both call.
    server.serve_thread = thread                          # type: ignore[attr-defined]
    url = f"http://{host}:{server.server_address[1]}/"
    print(f"schemagate studio: {url}   ({len(state.catalog._docs)} objects)")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:                                # noqa: BLE001
            pass
    return server


def main(url: Optional[str] = None, host: str = "127.0.0.1", port: int = 8770,
         open_browser: bool = True, include=None, exclude=None,
         config: Optional[str] = None, restrict_from_grants: bool = False,
         sample_values: bool = False,
         allow_remote_connect: Optional[bool] = None,
         demo: bool = False, forget: bool = False,
         remember_connection: bool = False) -> int:
    if forget:
        from . import remember
        print("forgot the remembered connection" if remember.forget()
              else "there was no remembered connection")
        return 0
    engine = None
    if url:
        # engine_from_url, not create_engine: it merges SCHEMAGATE_CONNECT_ARGS.
        # That variable exists for exactly the connection a URL cannot express,
        # and the README names an Autonomous Database wallet as the case. This
        # path called create_engine directly and dropped it, so
        #
        #     SCHEMAGATE_CONNECT_ARGS='{"config_dir": "./wallet", ...}' \
        #     schemagate studio --url oracle+oracledb://admin:pw@alias_high
        #
        # failed with DPY-4027 "no configuration directory specified" -- the
        # documented way to open the Studio on an ADB could not work at all.
        # The Connect panel was fine; only the flag was broken, which is why
        # nothing caught it.
        from .introspect import engine_from_url
        # Same reasoning as the Connect path: an idle pooled connection is not
        # a live one, and without pre_ping the first question after a quiet
        # spell fails against a database that never went away.
        engine = engine_from_url(url, pool_pre_ping=True, pool_recycle=1800)
        cat = Catalog(name="studio").bootstrap(engine, include=include,
                                               exclude=exclude,
                                               sample_values=sample_values)
        if restrict_from_grants:
            from .grants import restrict_from_grants as _rfg
            from .rls import restrict_from_policies as _rfp
            print(_rfg(cat, engine, report=True), file=sys.stderr)
            print(_rfp(cat, engine, report=True), file=sys.stderr)
        if config:
            from . import config as _config
            _config.apply(cat, _config.load(config))
        title = "Your database"
        blurb = f"{len(cat._docs)} objects reflected. Hints, restrictions and descriptions come from --config."
        questions: List[str] = []
    elif demo:
        from sqlalchemy import create_engine
        from .demo_schema import GOLDEN, demo_catalog
        cat = demo_catalog(name="studio")
        demo_url = cat._demo_url
        engine = create_engine(demo_url)
        title, blurb = "Demo schema", "42 objects, invented. Connect a database to replace them."
        questions = [q for q, _ in GOLDEN]
    else:
        # Nothing was asked for, so nothing is loaded. The page opens on its
        # Connect panel rather than on a schema nobody asked to see: a demo
        # standing in for the user's database is how someone ends up reading
        # invented table names as their own, and the header saying "connected"
        # over borrowed tables is worse than an empty page. `--demo` still
        # brings the sample schema up for anyone who wants a look first.
        cat = Catalog(name="studio")
        cat.index()
        # Named for what the tab is for, not for what it currently holds:
        # "No database" sits next to "Demo schema" as though it were a second
        # sample. The blurb carries the state instead.
        title = "Your database"
        blurb = "Nothing connected yet. Use the Database panel on the left."
        questions = []
    state = StudioState(cat, title, blurb, questions, engine=engine)
    state.is_demo = bool(demo and not url)
    # `--url` is a connection made before the page opened; the page must not
    # then ask for one.
    state.connected = bool(url)
    if url and engine is not None:
        # And it has to say *which* database, not just that there is one.
        # connections() answers with `self.connection_label if self.connected
        # else ""`, so a connection made this way reported an empty string:
        # the header switcher rendered "no database connected" over a live
        # catalog, and every saved connection showed as not-current because
        # `last_connect` was None. Two people in a row read that as "the
        # Studio cannot see my database".
        #
        # The Connect panel sets all three; this path set one of them. Both
        # are now the same three lines.
        state.connection_label = _describe_connection(
            url, {"url": url}, engine.dialect.name)
        state.last_connect = {"url": url}
    # On loopback, connecting needs no permission: the only person who can
    # reach the page is someone already sitting at a shell on this machine,
    # and they can open a database without asking the Studio to do it. That
    # holds for people, not for web pages in their browser, which can reach
    # 127.0.0.1 too; the session token and the Host and Origin checks in the
    # handler are what keep those out (GHSA-5fcm-hgr8-hff5). The
    # guard exists for the other case -- a Studio on 0.0.0.0 is a URL box
    # anyone on the network can use to make this server connect to hosts only
    # it can see. So the default follows the bind address rather than making
    # every local user pass a flag to get the feature the page is for.
    if allow_remote_connect is None:
        allow_remote_connect = host in ("127.0.0.1", "::1", "localhost")
    state.allow_connect = bool(allow_remote_connect)
    state.restrict_from_grants = restrict_from_grants
    state.sample_values = sample_values
    state.remember_connection = bool(remember_connection)
    state._load_rules()

    # Replay the last connection, if there is one and nothing more specific
    # was asked for. This is what stops a restart from meaning "type the
    # wallet directory and both passwords again" -- the connection outlives
    # the process that made it. --url and --demo are explicit instructions and
    # win; a saved connection only fills the otherwise-empty case.
    #
    # On a background thread, and the server starts first. Reflecting a real
    # schema across a network takes tens of seconds -- 30 against an
    # Autonomous Database -- and doing it before serve() meant the port was
    # not open for that whole time: the browser opened on a refused
    # connection, which looks exactly like a Studio that failed to start. The
    # page comes up immediately now and fills in when the reconnect lands.
    saved = None
    if not url and not demo and state.allow_connect:
        from . import remember
        saved = remember.default_connection()
        # And the model: a key saved once should not be typed again either.
        model = remember.default_model()
        if model:
            state.settings.update(model)

    server = serve(state, host, port, open_browser)

    if saved:
        def _reconnect():
            print("reconnecting to the remembered database...", file=sys.stderr)
            try:
                out = state.connect(dict(saved))
            except Exception as e:                        # noqa: BLE001
                out = {"error": f"{type(e).__name__}: {e}"}
            finally:
                state.connecting = False
            if out.get("error"):
                # A remembered connection that no longer works must not stop
                # the Studio -- the page is how someone fixes it.
                state.connect_error = out["error"]
                print(f"  could not reconnect: {out['error']}", file=sys.stderr)
                print("  (clear it with: schemagate studio --forget)", file=sys.stderr)
            else:
                print(f"  reconnected: {out['objects']} objects from "
                      f"{out['dialect']}", file=sys.stderr)

        state.connecting = True
        threading.Thread(target=_reconnect, daemon=True).start()

    # Wait in short slices rather than one long one. Python runs a signal
    # handler only between bytecodes in the main thread, and on Windows there
    # is no EINTR to break a wait early -- so `Event().wait(3600)` meant Ctrl+C
    # sat unhandled for up to an hour and the only way out was killing
    # python.exe. On Linux and macOS the wait is interrupted immediately, which
    # is why this survived: it was never broken on the machines it was written
    # on.
    thread = getattr(server, "serve_thread", None)
    try:
        while thread is not None and thread.is_alive():
            thread.join(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        # Without this the listening socket stays open until the process
        # exits, so an immediate restart fails with "address already in use".
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else None))
