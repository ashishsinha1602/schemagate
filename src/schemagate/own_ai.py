# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Your own AI model and key, set once and used wherever tables are selected.

::

    schemagate setup            # asks which AI, your key and the model; Enter skips

Optional. Until you run it nothing here does anything, no model is called and
``Catalog.select`` behaves exactly as it does on its own. An ``OPENAI_API_KEY``
that happens to be set does not turn it on either: calls cost money, so using
them is something you say yes to.

After it, every ``Catalog`` uses the model: the Python API, the CLI, the MCP
server, Studio, LangChain, LangGraph, LlamaIndex and Pydantic AI all select
through one method. On a server or in a container, say the same thing with
variables instead::

    SCHEMAGATE_AI_MODEL=openai:MODEL      # or anthropic:, gemini:, compatible:
    SCHEMAGATE_AI_KEY=...                 # or the provider's usual variable
    SCHEMAGATE_AI_URL=https://...         # compatible: only; any OpenAI-style address

``SCHEMAGATE_AI_MODEL=off`` ignores what ``setup`` saved.

**What the model does**: it reads the 20 best-ranked tables and says which ones
the question needs. What was selected without it stays exactly as it is, in the
same order; after it come the tables the model named that were missing, and the
tables an added one's keys point to, as for every other table selected. Nothing is
moved and nothing is removed, so it can add a table and never cost you one. If it
fails, the selection is the one you would have had without it.

**What is sent**, to the provider you chose and nobody else: the question, and for
those 20 tables the name and either the description or the first column names.
Never rows. Calls go straight from this computer to the provider, with the
standard library, so no SDK has to be installed.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .models import ObjectDoc, Scored

__all__ = ["OwnAI", "forget", "from_settings", "save", "setup"]

MODEL_ENV, KEY_ENV, URL_ENV = "SCHEMAGATE_AI_MODEL", "SCHEMAGATE_AI_KEY", "SCHEMAGATE_AI_URL"

#: name -> (what to call it, address, the variables its key usually lives in)
PROVIDERS: Dict[str, Tuple[str, str, Tuple[str, ...]]] = {
    "openai": ("OpenAI", "https://api.openai.com/v1", ("OPENAI_API_KEY",)),
    "anthropic": ("Anthropic (Claude)", "https://api.anthropic.com/v1", ("ANTHROPIC_API_KEY",)),
    "gemini": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta",
               ("GEMINI_API_KEY", "GOOGLE_API_KEY")),
    "compatible": ("Another OpenAI-style address (Azure, OpenRouter, Ollama, vLLM ...)", "", ()),
}

#: Seconds one question may wait for the model (longer for one on this computer, which
#: may have to load first), and how long a model that failed is left alone, so one that
#: is down costs one wait and not one per question.
TIMEOUT, LOCAL_TIMEOUT = 15.0, 60.0
RETRY_AFTER = 60.0

_KEYRING = "schemagate-ai"
_MAX_REPLY = 4 << 20
_log = logging.getLogger("schemagate.own_ai")


class AIError(RuntimeError):
    """The provider could not be reached or refused. The text never holds the key."""


def _is_local(url: str) -> bool:
    return urllib.parse.urlsplit(url).hostname in ("localhost", "127.0.0.1", "::1")


class OwnAI:
    """One model at one provider. ``complete(system, prompt)`` is all a reranker needs."""

    def __init__(self, provider: str, model: str, key: Optional[str] = None, url: Optional[str] = None,
                 timeout: Optional[float] = None, stored: bool = False):
        if provider not in PROVIDERS:
            raise ValueError(f"unknown AI provider {provider!r}; use one of {', '.join(PROVIDERS)}")
        self.provider, self.model = provider, model
        self.url = (url or PROVIDERS[provider][1]).strip().rstrip("/")
        if not self.url:
            raise ValueError(f"{provider} needs an address, for example http://localhost:11434/v1")
        scheme = urllib.parse.urlsplit(self.url).scheme
        if scheme != "https" and not (scheme == "http" and _is_local(self.url)):
            raise ValueError("the AI address must be https:// (http:// only for this computer)")
        self.name = f"{provider}:{model}"
        self.timeout = timeout or (LOCAL_TIMEOUT if _is_local(self.url) else TIMEOUT)
        self._key, self._stored, self._paused_until = key, stored, 0.0

    def __repr__(self) -> str:
        return f"OwnAI({self.name!r})"                # never the key

    @property
    def paused(self) -> bool:
        """It failed a moment ago and is being left alone."""
        return time.monotonic() < self._paused_until

    def _get_key(self) -> str:
        # Read at the first call, not when a Catalog is built: opening the system's credential store is
        # slow, and may ask the user something.
        if self._key is None:
            self._key = (_read_key(self.provider) if self._stored else None) or _usual_key(self.provider)[1] or ""
        return self._key

    def _call(self, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        from .service import _NoRedirect
        key = self._get_key()
        if not key and not _is_local(self.url):
            raise AIError("no key for it was found")
        headers = {"Content-Type": "application/json", "User-Agent": "schemagate"}
        if self.provider == "anthropic":
            headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        elif self.provider == "gemini":
            headers["x-goog-api-key"] = key
        elif key:
            headers["Authorization"] = "Bearer " + key
        try:
            req = urllib.request.Request(self.url + path, headers=headers,
                                         data=None if body is None else json.dumps(body).encode("utf-8"))
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=self.timeout) as r:
                raw = r.read(_MAX_REPLY + 1)
            if len(raw) > _MAX_REPLY:
                raise AIError("the reply is too large")
            return json.loads(raw)
        except urllib.error.HTTPError as e:
            raise AIError(f"HTTP {e.code}: {_message(e.read(20000), key)}") from None
        except (OSError, ValueError) as e:
            text = str(getattr(e, "reason", None) or e) or type(e).__name__
            raise AIError((text.replace(key, "***") if key else text)[:200]) from None

    def models(self) -> List[str]:
        """The models this key may use. Free to ask, so it also says whether the key works."""
        got = self._call("/models?pageSize=1000" if self.provider == "gemini" else
                         "/models?limit=1000" if self.provider == "anthropic" else "/models")
        if self.provider == "gemini":
            return [m["name"].split("/", 1)[-1] for m in got.get("models") or []
                    if "generateContent" in (m.get("supportedGenerationMethods") or [])]
        rows = [m for m in got.get("data") or [] if m.get("id")]
        if rows and all(isinstance(m.get("created"), (int, float)) for m in rows):
            rows.sort(key=lambda m: -m["created"])
        return [str(m["id"]) for m in rows]

    def ask(self, system: str, prompt: str, max_tokens: int = 4096) -> str:
        """One question, one reply. Raises AIError."""
        # No temperature, and no token limit where the API does not insist on one: each is refused by some
        # current model, and a reasoning model spends a small limit before it writes anything.
        try:
            if self.provider == "anthropic":
                got = self._call("/messages", {"model": self.model, "max_tokens": max(max_tokens, 4096), "system": system,
                                               "messages": [{"role": "user", "content": prompt}]})
                text = "".join(b.get("text") or "" for b in got["content"] if b.get("type") == "text")
            elif self.provider == "gemini":
                got = self._call(f"/models/{urllib.parse.quote(self.model, safe='')}:generateContent",
                                 {"systemInstruction": {"parts": [{"text": system}]},
                                  "contents": [{"role": "user", "parts": [{"text": prompt}]}]})
                text = "".join(p.get("text") or "" for p in got["candidates"][0]["content"]["parts"]
                               if not p.get("thought"))
            else:
                got = self._call("/chat/completions", {"model": self.model, "messages": [
                    {"role": "system", "content": system}, {"role": "user", "content": prompt}]})
                text = got["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError):
            raise AIError("the reply was not in the expected form") from None
        if not text.strip():
            raise AIError("the reply was empty")
        return text

    def complete(self, system: str, prompt: str, max_tokens: int = 4096) -> str:
        """``ask`` for a running selection: after a failure the model is left alone for a minute."""
        if self.paused:
            raise AIError("left alone after a failure")
        try:
            return self.ask(system, prompt, max_tokens)
        except AIError as e:
            self._paused_until = time.monotonic() + RETRY_AFTER
            _log.warning("%s not used (%s); selecting without it", self.name, e)
            raise


def _message(raw: bytes, key: str) -> str:
    text = raw.decode("utf-8", "replace")
    try:
        data = json.loads(text)
        err = (data[0] if isinstance(data, list) else data).get("error")
        text = err.get("message") if isinstance(err, dict) else err or text
    except (ValueError, AttributeError, IndexError):
        pass
    text = " ".join(str(text).split())
    return (text.replace(key, "***") if key else text)[:200]


# ---------------- what it adds to a selection ----------------

def _lookups(docs: Sequence[ObjectDoc], principal: Any) -> Dict[str, List[str]]:
    """For each of ``docs``, the tables its own keys point to, over columns this caller may read."""
    by_qname = {d.qname.lower(): d for d in docs}
    by_name: Dict[str, List[ObjectDoc]] = {}
    for d in docs:
        by_name.setdefault((d.name or "").lower(), []).append(d)
    hidden = {d.qname: {c.name.lower() for c in d.columns} - {c.name.lower() for c in d.visible_columns(principal)}
              for d in docs}
    own: Dict[str, List[str]] = {d.qname: [] for d in docs}
    for d in docs:
        for fk in d.foreign_keys:
            ref = (fk.ref_table or "").lower()
            same = by_name.get(ref.split(".")[-1], [])
            targets = [by_qname[ref]] if ref in by_qname else [t for t in same if t.schema == d.schema] or same
            for t in targets:
                if (t is not d and not hidden[d.qname] & {c.lower() for c in fk.columns}
                        and not hidden[t.qname] & {c.lower() for c in fk.ref_columns}):
                    own[d.qname].append(t.qname)
    return own


def add_needed(ai: Any, question: str, chosen: Sequence[Scored], ranked: Sequence[ObjectDoc], principal: Any = None,
               top_k: int = 6, candidates: int = 20, expand_fks: bool = True) -> Tuple[List[Scored], bool]:
    """What to put after ``chosen``, and whether the model answered.

    ``ranked`` is every table this caller may see, best first: the model is shown the first
    ``candidates`` of them and nothing outside the list can come back. With the compiled add-on
    (``schemagate-select``) installed, its version runs instead: it also joins the named tables to each other.
    """
    from .service import compiled
    module = compiled()
    if module is not None and callable(getattr(module, "add_needed", None)):
        return module.add_needed(ai, question, chosen, ranked, principal, top_k, candidates, expand_fks)
    from .rerank import SYSTEM, build_prompt, parse_choice
    head = list(ranked[:candidates])
    try:
        reply = ai.complete(SYSTEM.format(k=top_k), build_prompt(question, head, top_k))
        wanted = [head[i - 1].qname for i in parse_choice(reply, len(head), top_k)]
    except Exception:                                 # noqa: BLE001 -- never worse than selecting without it
        return [], False
    if not wanted:
        return [], False
    docs = {d.qname: d for d in ranked}
    have = {h.doc.qname for h in chosen}
    more: List[Scored] = []

    def add(names: Sequence[str], reason: str) -> None:
        for q in names:
            if q not in have:
                have.add(q)
                more.append(Scored(docs[q], 0.0, reason))

    fresh = [q for q in wanted if q not in have]
    add(fresh, "model")
    own = _lookups(ranked, principal) if expand_fks and fresh else {}
    for q in fresh if expand_fks else []:
        add(own[q], "fk")
    return more, True


# ---------------- where the choice and the key are kept ----------------

def _path() -> Path:
    from . import remember
    return remember.path().parent / "ai.json"


def _usual_key(provider: str) -> Tuple[str, Optional[str]]:
    """(variable, key) from the provider's usual environment variables."""
    for var in PROVIDERS[provider][2]:
        if (os.environ.get(var) or "").strip():
            return var, os.environ[var].strip()
    return "", None


def _saved() -> Dict[str, Any]:
    try:
        data = json.loads(_path().read_text("utf-8"))
    except (OSError, ValueError, RuntimeError):       # RuntimeError: a container user with no home directory
        return {}
    ok = isinstance(data, dict) and data.get("provider") in PROVIDERS and isinstance(data.get("model"), str)
    return data if ok and data["model"] else {}


def _read_key(provider: str) -> Optional[str]:
    data = _saved()
    if data.get("key"):
        return str(data["key"])
    if data.get("key_in") == "keyring":
        from .dbprofiles import _keyring
        try:
            return _keyring().get_password(_KEYRING, provider)
        except Exception:                             # noqa: BLE001 -- not installed here, locked, or absent
            return None
    return None


def save(provider: str, model: str, key: Optional[str] = None, url: Optional[str] = None) -> str:
    """Keep the choice for every later run. Returns where the key went, for the person to read.

    The system's credential store when ``keyring`` is installed, as the MCP package has it; otherwise the
    owner-only file that holds the choice, as Studio does with a saved model. With no ``key`` none is kept
    and the provider's own variable is read at run time.
    """
    from . import remember
    from .dbprofiles import _keyring
    OwnAI(provider, model, key, url)                  # refuse now what would be refused later
    forget()
    data: Dict[str, Any] = {"provider": provider, "model": model}
    if url:
        data["url"] = url
    where = "no key is saved"
    if key:
        try:
            _keyring().set_password(_KEYRING, provider, key)
            data["key_in"] = "keyring"
            where = "your key is in this computer's credential store"
        except Exception:                             # noqa: BLE001 -- no keyring, or no usable store
            data["key"] = key
            where = f"your key is in {_path()}, a file only your user should be able to read"
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    remember._harden(p.parent, remember._DIR_MODE)
    with os.fdopen(os.open(p, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    remember._harden(p)
    return where


def forget() -> bool:
    """Delete the saved choice and key. True if there was one."""
    data = _saved()
    if data.get("key_in") == "keyring":
        from .dbprofiles import _keyring
        try:
            _keyring().delete_password(_KEYRING, data["provider"])
        except Exception:                             # noqa: BLE001 -- already gone
            pass
    try:
        _path().unlink()
        return True
    except (OSError, RuntimeError):
        return False


def from_settings(env: Optional[Mapping[str, str]] = None) -> Optional[OwnAI]:
    """The model the environment or ``schemagate setup`` names, or None, which is the default."""
    env = os.environ if env is None else env
    spec = (env.get(MODEL_ENV) or "").strip()
    if spec.lower() in ("off", "none", "0"):
        return None
    if spec:
        provider, _, model = spec.partition(":")
        if not model.strip():
            raise ValueError(f"{MODEL_ENV} must look like openai:MODEL ({', '.join(PROVIDERS)})")
        return OwnAI(provider.strip().lower(), model.strip(), (env.get(KEY_ENV) or "").strip() or None,
                     (env.get(URL_ENV) or "").strip() or None)
    data = _saved()
    if not data:
        return None
    try:
        return OwnAI(data["provider"], data["model"], url=data.get("url"), stored=True)
    except ValueError:                                # a file edited by hand must not stop a selection
        return None


# ---------------- schemagate setup ----------------

#: Picking tables is a small job, so the small, fast models are offered first.
_SMALL = ("mini", "nano", "haiku", "flash", "lite", "small")
_NOT_CHAT = ("audio", "tts", "realtime", "image", "transcribe", "embed", "search", "live", "moderation",
             "whisper", "dall", "sora", "codex", "instruct")


def _suggest(models: List[str]) -> List[str]:
    chat = [m for m in models if not any(w in m.lower() for w in _NOT_CHAT)]
    return ([m for m in chat if any(w in m.lower() for w in _SMALL)] or chat)[:8]


def setup(show: bool = False, off: bool = False, ask=input, ask_key=None) -> int:
    """``schemagate setup``. Asks, checks with one short question, then saves. Nothing is saved on a failure."""
    import getpass
    ask_key = ask_key or getpass.getpass
    if off:
        print("Removed your AI model and key." if forget() else "No AI model was set up.")
        return 0
    now = from_settings()
    print(f"AI model now: {now.name if now else 'none (schemagate works without one)'}")
    if show:
        return 0
    if ask is input and not sys.stdin.isatty():
        print(f"schemagate: setup asks questions, so run it in a terminal; on a server set {MODEL_ENV} and {KEY_ENV}",
              file=sys.stderr)
        return 2
    print("\nOptional: let your own AI model help pick the tables. You pay your provider for the calls,\n"
          "one short call per question. It is sent the question, and the names and descriptions (or\n"
          "column names) of up to 20 tables. Never your rows.\n")
    names = list(PROVIDERS)
    for i, n in enumerate(names, 1):
        print(f"  {i}. {PROVIDERS[n][0]}")
    skipped = "\nNothing changed. schemagate works as it did; run `schemagate setup` any time."
    try:
        pick = ask("Which one? (number, or Enter to skip) ").strip().lower()
        if not pick:
            print(skipped)
            return 0
        provider = names[int(pick) - 1] if pick.isdigit() and 1 <= int(pick) <= len(names) else pick
        if provider not in PROVIDERS:
            print(f"schemagate: {pick!r} is not one of them; nothing changed", file=sys.stderr)
            return 2
        url = ask("Address (for example http://localhost:11434/v1): ").strip() if provider == "compatible" else None
        var, usual = _usual_key(provider)
        hint = f" (Enter to use {var}, which is set)" if usual else " (Enter if it needs none)" if url else ""
        key = ask_key(f"Your API key, not shown as you type{hint}: ").strip() or None
        if not key and not usual and not url:
            print(skipped)
            return 0
        try:
            ai = OwnAI(provider, "?", key or usual, url)   # the same time limit as a real question
        except ValueError as e:
            print(f"schemagate: {e}; nothing changed", file=sys.stderr)
            return 2
        try:
            models = _suggest(ai.models())
        except AIError as e:
            if str(e).startswith(("HTTP 400", "HTTP 401", "HTTP 403")):
                print(f"schemagate: {PROVIDERS[provider][0]} did not accept the key ({e}); nothing changed",
                      file=sys.stderr)
                return 1
            models = []                               # some gateways have no list; the test below decides
        for m in models:
            print(f"  {m}")
        model = ask("Model" + (f" (Enter for {models[0]})" if models else "") + ": ").strip() or (models or [""])[0]
        if not model:
            print(skipped)
            return 0
        ai.model = model
        try:
            ai.ask("You pick the database tables needed to answer a question. Reply with only the numbers.",
                   "Candidates:\n1. orders\n2. employees\n\nQuestion: how many orders?")
        except AIError as e:
            print(f"schemagate: {provider}:{model} did not answer ({e}); nothing changed", file=sys.stderr)
            return 1
    except (EOFError, KeyboardInterrupt):
        print(skipped)
        return 0
    try:
        where = save(provider, model, key, url)
    except (OSError, RuntimeError) as e:
        print(f"schemagate: it works, but could not be saved ({e})", file=sys.stderr)
        return 1
    print(f"\nIt works. schemagate now uses {provider}:{model}; {where}.\n"
          "Restart anything that is already running. To undo: schemagate setup --off")
    return 0
