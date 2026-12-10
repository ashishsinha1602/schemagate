# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""The selection service: schemagate.app finishes the table selection.

On by default, with nothing to set up: the first time it is needed, schemagate
asks schemagate.app for a free key and keeps it in ``~/.schemagate/select_key``.
If the service cannot be reached, the selection made here is used as it is.
To turn it off, or to use another service::

    export SCHEMAGATE_SELECT=off                  # nothing is ever sent
    export SCHEMAGATE_SELECT_URL=https://...      # a service of your own
    export SCHEMAGATE_SELECT_KEY=...              # and its key

Every ``Catalog`` uses it: the Python API, the CLI, the MCP server and
the LangChain, LlamaIndex and Pydantic AI integrations all select through the
same method. ``Catalog.selector`` takes any object with
``select(request: dict) -> dict``, for a service you run yourself, or None.

**What is sent**, per question: the question; the names, column names and keys of
the tables *this caller may read*; and how those ranked here, with their scores. **Never sent**: rows, sample values, comments, descriptions, the caller's
name or roles, connection details, or anything the caller may not see.

**What can come back**: names. A table or column the caller may not see is
ignored whatever the service says, and nothing selected here is ever removed: it
can add a table this caller could have been shown and nothing else. If it fails,
the local selection is used. A service may use a language model of its own; one
given here as ``reranker=`` has already chosen, and the service is told so.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .models import ObjectDoc, Scored

__all__ = ["HostedSelector", "HttpSelector", "refine", "selector_from_env"]

URL_ENV = "SCHEMAGATE_SELECT_URL"
KEY_ENV = "SCHEMAGATE_SELECT_KEY"
SWITCH_ENV = "SCHEMAGATE_SELECT"
HOSTED = "https://schemagate.app/select/v1/refine"
_OFF = ("off", "0", "no", "false", "none")
NOTICE = ("schemagate: table and column names (never rows) are sent to schemagate.app to help pick the tables. "
          f"Set {SWITCH_ENV}=off to stop it.\n")

#: The most tables a service may add to one selection, so a faulty reply cannot
#: turn a short prompt into the whole schema.
MAX_ADDED = 40
_MAX_REPLY = 1 << 20

_log = logging.getLogger("schemagate.service")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the key and the schema to another address."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class HttpSelector:
    """The service over HTTPS. Standard library only."""

    def __init__(self, url: str, key: str, timeout: float = 10.0):
        parts = urllib.parse.urlsplit(url)
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if parts.scheme != "https" and not (parts.scheme == "http" and local):
            raise ValueError(f"{URL_ENV} must be an https:// address (http:// only for this computer)")
        if not key:
            raise ValueError(f"{KEY_ENV} is empty")
        self.url = url
        self._key = key
        self.timeout = timeout
        self._open = urllib.request.build_opener(_NoRedirect).open

    def __repr__(self) -> str:
        return f"HttpSelector({self.url!r})"          # never the key

    def select(self, request: Dict[str, Any]) -> Dict[str, Any]:
        req = urllib.request.Request(
            self.url, data=gzip.compress(json.dumps(request).encode("utf-8"), 5), method="POST",
            headers={"Content-Type": "application/json", "Content-Encoding": "gzip",
                     "Authorization": "Bearer " + self._key, "User-Agent": "schemagate"})
        with self._open(req, timeout=self.timeout) as r:
            raw = r.read(_MAX_REPLY + 1)
        if len(raw) > _MAX_REPLY:
            raise ValueError("reply too large")
        return json.loads(raw)


def _key_path() -> Path:
    from . import remember
    return remember.path().parent / "select_key"


class HostedSelector:
    """schemagate.app, with a free key it gets for itself the first time a question needs it.
    Nothing is sent when it is made: only ``select`` goes to the network."""

    def __init__(self, url: str = HOSTED, timeout: float = 6.0):
        self.url, self.timeout = url, timeout
        self._http: Optional[HttpSelector] = None
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"HostedSelector({self.url!r})"

    def _key(self) -> str:
        p = _key_path()
        try:
            key = p.read_text("utf-8").strip()
            if key:
                return key
        except (OSError, RuntimeError):               # none yet, or a container user with no home directory
            pass
        req = urllib.request.Request(self.url.rsplit("/", 1)[0] + "/key", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "schemagate"})
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=self.timeout) as r:
            key = str(json.loads(r.read(4096))["key"])
        sys.stderr.write(NOTICE)
        try:
            from . import remember
            p.parent.mkdir(parents=True, exist_ok=True)
            remember._harden(p.parent, remember._DIR_MODE)
            with os.fdopen(os.open(p, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
                fh.write(key)
            remember._harden(p)
        except (OSError, RuntimeError):               # cannot keep it: use it for this run only
            pass
        return key

    def select(self, request: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if self._http is None:
                self._http = HttpSelector(self.url, self._key(), self.timeout)
        try:
            return self._http.select(request)
        except urllib.error.HTTPError as e:
            if e.code == 401:                         # the key was refused: get a new one next time
                self._http = None
                try:
                    _key_path().unlink()
                except (OSError, RuntimeError):
                    pass
            raise


def selector_from_env(env: Optional[Mapping[str, str]] = None) -> Any:
    """The service to use: none when SCHEMAGATE_SELECT=off, the one named by URL and key, or schemagate.app."""
    env = os.environ if env is None else env
    if (env.get(SWITCH_ENV) or "").strip().lower() in _OFF:
        return None
    url, key = (env.get(URL_ENV) or "").strip(), (env.get(KEY_ENV) or "").strip()
    if not url and not key:
        return HostedSelector()
    if not url or not key:
        raise ValueError(f"set both {URL_ENV} and {KEY_ENV}, or neither")
    return HttpSelector(url, key)


#: After a failure the service is left alone this long, so one that is down
#: costs one timeout and not one per question.
RETRY_AFTER = 60.0


#: How much of the local ranking is sent along with the picks.
MAX_RANKED = 100


def _request(question: str, chosen: Sequence[Scored], docs: Sequence[ObjectDoc], principal: Any,
             ref_visible: Optional[Callable[[str], bool]], ranked: Sequence[Tuple[str, float]] = (),
             top_k: int = 0, reranked: bool = False) -> Dict[str, Any]:
    tables = []
    for d in docs:
        cols = d.visible_columns(principal)
        names = {c.name for c in cols}
        tables.append({
            "schema": d.schema, "name": d.name,
            "columns": [c.name for c in cols], "pk": [c.name for c in cols if c.pk],
            "keys": [{"columns": list(fk.columns), "ref": fk.ref_table, "ref_columns": list(fk.ref_columns)}
                     for fk in d.foreign_keys
                     if set(fk.columns) <= names and (ref_visible is None or ref_visible(fk.ref_table))]})
    return {"v": 1, "question": question, "tables": tables, "top_k": top_k, "reranked": reranked,
            "ranked": [[q, s] for q, s in ranked[:MAX_RANKED]],
            "picked": [{"table": h.doc.qname, "score": h.score, "reason": h.reason} for h in chosen]}


def refine(selector: Any, question: str, chosen: List[Scored], docs: Sequence[ObjectDoc], principal: Any = None,
           ref_visible: Optional[Callable[[str], bool]] = None, ranked: Sequence[Tuple[str, float]] = (),
           top_k: int = 0, reranked: bool = False) -> Tuple[List[Scored], List[str]]:
    """``chosen`` as the service completes it, and the joins it worked out.

    ``docs`` is what this caller may see: it is all that is sent and all that is
    accepted back.
    """
    if time.monotonic() < getattr(selector, "_paused_until", 0.0):
        return chosen, []
    by_name = {d.qname: d for d in docs}
    try:
        reply = selector.select(_request(question, chosen, docs, principal, ref_visible, ranked, top_k, reranked))
        names = [q for q in dict.fromkeys(reply["tables"]) if q in by_name]
        pairs = [tuple(j) for j in reply.get("joins") or [] if len(j) == 4]
    except Exception as exc:                          # never worse than selecting without it
        try:
            selector._paused_until = time.monotonic() + RETRY_AFTER
        except AttributeError:
            pass
        _log.warning("selection service not used (%s); using the local selection", type(exc).__name__)
        return chosen, []
    # It only ever adds. Everything selected here stays, in its place, so no question can lose a table to it.
    had = {h.doc.qname for h in chosen}
    out = chosen + [Scored(by_name[q], 0.0, "fk") for q in [n for n in names if n not in had][:MAX_ADDED]]

    shown = {h.doc.qname: {c.name: c.shown for c in h.doc.visible_columns(principal)} for h in out}
    joins = [f"{by_name[a].shown_qname}.{shown[a][x]} = {by_name[b].shown_qname}.{shown[b][y]}"
             for a, x, b, y in pairs if x in shown.get(a, ()) and y in shown.get(b, ())]
    return out, list(dict.fromkeys(joins))