"""The user's own AI model (`schemagate setup`): off by default, never worse, never leaks the key."""
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from schemagate import Catalog, Principal, own_ai
from schemagate.own_ai import AIError, OwnAI, from_settings, save, setup

KEY = "sk-secret-1234567890"


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    for v in ("SCHEMAGATE_AI_MODEL", "SCHEMAGATE_AI_KEY", "SCHEMAGATE_AI_URL", "OPENAI_API_KEY",
              "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("SCHEMAGATE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("schemagate.dbprofiles._keyring", lambda: None)


class FakeKeyring(dict):
    def set_password(self, s, n, p):
        self[s, n] = p

    def get_password(self, s, n):
        return self.get((s, n))

    def delete_password(self, s, n):
        del self[s, n]


@pytest.fixture
def server(monkeypatch):
    """A stand-in for all three providers, speaking each one's own format."""
    class H(BaseHTTPRequestHandler):
        seen, reply, status, models = [], "2, 1", 200, ["big-1", "small-mini", "small-mini-tts"]

        def log_message(self, *a):
            pass

        def _send(self, data):
            if H.status != 200:
                data = {"error": {"message": f"bad key {KEY} given"}}
            raw = json.dumps(data).encode()
            self.send_response(H.status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            H.seen.append((self.path, dict(self.headers), None))
            self._send({"models": [{"name": "models/" + m, "supportedGenerationMethods": ["generateContent"]}
                                   for m in H.models]} if "pageSize" in self.path else
                       {"data": [{"id": m} for m in H.models]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            H.seen.append((self.path, dict(self.headers), body))
            if self.path.endswith("/messages"):
                self._send({"content": [{"type": "thinking", "thinking": "9"}, {"type": "text", "text": H.reply}]})
            elif self.path.endswith(":generateContent"):
                self._send({"candidates": [{"content": {"parts": [{"text": "9", "thought": True}, {"text": H.reply}]}}]})
            else:
                self._send({"choices": [{"message": {"content": H.reply}}]})

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/v1"
    monkeypatch.setattr(own_ai, "PROVIDERS", {k: (n, url if u else "", v) for k, (n, u, v) in own_ai.PROVIDERS.items()})
    H.url = url
    yield H
    srv.shutdown()
    srv.server_close()


class Model:
    """Picks the tables it is told to, by name."""
    paused = False

    def __init__(self, *want, fail=False):
        self.want, self.fail, self.prompts = want, fail, []

    def complete(self, system, prompt, max_tokens=0):
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError("down")
        rows = [ln.split(". ", 1) for ln in prompt.splitlines() if ln[:1].isdigit()]
        return ", ".join(n for n, rest in rows if rest.split(" --")[0].split(".")[-1] in self.want)


# ---------------- off unless asked for ----------------

def test_off_by_default_even_with_a_key_in_the_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert from_settings() is None and Catalog().ai is None


def test_no_home_directory_is_not_an_error(monkeypatch):
    monkeypatch.delenv("SCHEMAGATE_HOME")

    def nowhere():
        raise RuntimeError("Could not determine home directory.")
    monkeypatch.setattr("pathlib.Path.home", nowhere)
    assert Catalog().ai is None


@pytest.mark.parametrize("text", ["", "{", "[]", '{"provider": "nobody", "model": "m"}', '{"provider": "openai"}',
                                  '{"provider": "compatible", "model": "m"}'])
def test_a_damaged_file_is_ignored(text):
    p = own_ai._path()
    p.parent.mkdir(parents=True)
    p.write_text(text, "utf-8")
    assert Catalog().ai is None


def test_a_selection_without_it_is_the_same_as_reranker_false(cat):
    assert cat.ai is None
    assert cat.select("revenue by month").to_dict() == cat.select("revenue by month", reranker=False).to_dict()


# ---------------- what it does to a selection ----------------

Q = "total revenue by month"


def test_the_list_stays_as_it_is_and_only_grows_at_the_end(cat):
    base = cat.select(Q, top_k=2).to_dict()["hits"]
    grew = 0
    for d in list(cat._docs.values()):
        cat.ai = Model(d.name)
        got = cat.select(Q, top_k=2).to_dict()["hits"]
        assert got[:len(base)] == base, d.name              # same tables, same order, same scores
        new = got[len(base):]
        grew += bool(new)
        assert [h["reason"] for h in new] == ["model"] * bool(new) + ["fk"] * (len(new) - 1), new
    assert grew


def test_a_table_the_model_names_twice_or_that_is_already_there_changes_nothing(cat):
    base = cat.select(Q, top_k=3)
    cat.ai = Model(base.objects[0].name)
    assert cat.select(Q, top_k=3).to_dict() == base.to_dict() and cat.ai.prompts


def chain(hidden=None, broken=None):
    """a <- ab -> b <- bc -> c, and a table no key reaches."""
    from schemagate.models import Column, ForeignKey, ObjectDoc
    c = Catalog()

    def add(name, *keys):
        cols = [Column(name="id", type="INT", pk=True)] + [Column(name=f"{k}_id", type="INT") for k in keys]
        for col in cols:
            if (name, col.name) == broken:
                col.roles = ["nobody"]
        c.add(ObjectDoc(name=name, schema="s", kind="TABLE", columns=cols,
                        foreign_keys=[ForeignKey([f"{k}_id"], k, ["id"]) for k in keys]))
    for spec in (("a",), ("ab", "a", "b"), ("b",), ("bc", "b", "c"), ("c",), ("lonely",)):
        add(*spec)
    if hidden:
        c.restrict(hidden, ["nobody"])
    return c


@pytest.mark.parametrize("want,start,kw,added", [
    (["ab"], ["a"], {}, ["s.ab", "s.b"]),                    # and the table its own key points to
    (["a", "bc"], ["a"], {}, ["s.bc", "s.b", "s.c"]),
    (["a", "b"], ["a"], {}, ["s.b"]),
    (["a", "b"], ["a", "b"], {}, []),                        # nothing new named, nothing added
    (["a", "lonely"], ["a"], {}, ["s.lonely"]),
    (["ab"], ["a"], {"broken": ("ab", "b_id")}, ["s.ab"])])  # a key over a column this caller may not read
def test_what_the_model_names_is_added_with_its_lookups(want, start, kw, added):
    from schemagate.models import Scored
    from schemagate.own_ai import add_needed
    c, who = chain(**kw), Principal("t:u")
    docs = [d for d in c._docs.values() if c._visible(d, who)]
    have = [Scored(c._docs["s." + n], 1.0, "hybrid") for n in start]
    more, answered = add_needed(Model(*want), "q", have, docs, who)
    assert answered and sorted(h.doc.qname for h in more) == sorted(added)
    assert all(c._visible(h.doc, who) for h in more)


def test_the_keys_of_an_added_table_are_left_out_with_expand_fks_off():
    from schemagate.models import Scored
    from schemagate.own_ai import add_needed
    c = chain()
    more, _ = add_needed(Model("ab"), "q", [Scored(c._docs["s.a"], 1.0, "hybrid")], list(c._docs.values()), expand_fks=False)
    assert [h.doc.qname for h in more] == ["s.ab"]


def test_a_model_that_fails_leaves_the_selection_as_it_was(cat):
    base = cat.select(Q, top_k=3).to_dict()
    cat.ai = Model(fail=True)
    assert cat.select(Q, top_k=3).to_dict() == base
    assert cat.ai.prompts


def test_an_explicit_reranker_still_wins_and_false_turns_it_off(cat):
    cat.ai, mine = Model(), Model()
    cat.select(Q, top_k=2, reranker=mine)
    cat.select(Q, top_k=2, reranker=False)
    assert mine.prompts and not cat.ai.prompts


def test_it_never_sees_or_adds_a_table_the_caller_may_not_read(cat):
    hidden = cat.select(Q, top_k=1).objects[0]
    cat.restrict(hidden.qname, ["finance"])
    cat.ai = Model(hidden.name)
    sel = cat.select(Q, top_k=2, principal=Principal("t:guest"))
    assert hidden.qname not in sel.table_names
    assert all(f". {hidden.qname} --" not in p for p in cat.ai.prompts)


def test_no_call_when_every_table_is_already_selected(cat):
    cat.ai = Model()
    cat.select(Q, top_k=len(cat._docs))
    assert not cat.ai.prompts


def test_the_selection_service_is_asked_once_and_told_the_truth(cat):
    class Service:
        calls = []

        def select(self, request):
            self.calls.append(request["reranked"])
            return {"tables": []}
    cat.selector, cat.ai = Service(), Model()
    cat.ai = Model(cat.select(Q, top_k=1, reranker=False).objects[0].name)
    Service.calls.clear()
    cat.select(Q, top_k=2)
    cat.ai.fail = True
    cat.select(Q, top_k=2)
    assert Service.calls == [True, False]


def test_golden_questions_do_not_spend_the_users_money(cat):
    from schemagate.golden import Golden, run
    cat.ai = Model()
    run(cat, [Golden("revenue", ["invoice"], "table")], top_k=2)
    assert not cat.ai.prompts


# ---------------- the three formats ----------------

@pytest.mark.parametrize("provider,header,path", [
    ("openai", "Authorization", "/v1/chat/completions"), ("anthropic", "X-api-key", "/v1/messages"),
    ("gemini", "X-goog-api-key", "/v1/models/small-mini:generateContent"), ("compatible", "Authorization", "/v1/chat/completions")])
def test_each_provider_is_asked_in_its_own_format(server, provider, header, path):
    ai = OwnAI(provider, "small-mini", KEY, server.url if provider == "compatible" else None)
    assert ai.complete("SYS", "ASK") == "2, 1"           # and the model's thinking is not part of the answer
    got_path, headers, body = server.seen[-1]
    assert got_path == path and KEY not in got_path and KEY not in json.dumps(body)
    assert {k.lower(): v for k, v in headers.items()}[header.lower()].endswith(KEY)
    assert "SYS" in json.dumps(body) and "ASK" in json.dumps(body) and "temperature" not in body
    assert ai.models()[:2] == ["big-1", "small-mini"]


def test_the_key_is_never_in_an_error_a_log_or_a_repr(server, caplog):
    server.status = 401
    ai = OwnAI("openai", "m", KEY)
    with caplog.at_level(logging.DEBUG), pytest.raises(AIError) as e:
        ai.complete("s", "p")
    assert KEY not in str(e.value) + caplog.text + repr(ai) and "HTTP 401" in str(e.value)


def test_after_a_failure_it_is_left_alone_for_a_while(server, monkeypatch):
    server.status = 500
    ai = OwnAI("openai", "m", KEY)
    for _ in range(3):
        with pytest.raises(AIError):
            ai.complete("s", "p")
    assert len(server.seen) == 1 and ai.paused
    server.status, ai._paused_until = 200, 0.0
    assert ai.complete("s", "p") == "2, 1"


@pytest.mark.parametrize("url", ["http://example.com/v1", "ftp://x", "file:///etc/passwd", ""])
def test_the_key_only_travels_encrypted(url):
    with pytest.raises(ValueError):
        OwnAI("compatible", "m", KEY, url)


def test_setup_waits_no_longer_than_a_real_question(server, monkeypatch):
    """It used to accept a model too slow for every question that followed."""
    limits = []
    monkeypatch.setattr(OwnAI, "ask", lambda self, *a, **k: limits.append(self.timeout) or "1")
    assert setup(ask=answers("4", server.url, "small-mini"), ask_key=answers("")) == 0
    assert limits == [from_settings().timeout] == [own_ai.LOCAL_TIMEOUT]
    assert OwnAI("compatible", "m", KEY, "https://example.com/v1").timeout == own_ai.TIMEOUT


# ---------------- settings ----------------

def test_variables_for_a_server(monkeypatch, server):
    monkeypatch.setenv("SCHEMAGATE_AI_MODEL", "compatible:llama3.2:3b")
    monkeypatch.setenv("SCHEMAGATE_AI_URL", server.url)
    ai = Catalog().ai
    assert ai.model == "llama3.2:3b" and ai.complete("s", "p") == "2, 1"
    monkeypatch.setenv("SCHEMAGATE_AI_MODEL", "openai")
    with pytest.raises(ValueError, match="openai:MODEL"):
        Catalog()


def test_off_ignores_what_was_saved(monkeypatch):
    save("openai", "m", KEY)
    assert Catalog().ai.name == "openai:m"
    monkeypatch.setenv("SCHEMAGATE_AI_MODEL", "off")
    assert Catalog().ai is None


def test_the_credential_store_is_used_when_there_is_one(monkeypatch, server):
    kr = FakeKeyring()
    monkeypatch.setattr("schemagate.dbprofiles._keyring", lambda: kr)
    assert "credential store" in save("openai", "m", KEY)
    assert KEY not in own_ai._path().read_text("utf-8") and list(kr.values()) == [KEY]
    assert from_settings().complete("s", "p") == "2, 1"
    assert own_ai.forget() and not kr and from_settings() is None


def test_without_one_the_key_is_in_the_file_and_the_person_is_told(server):
    where = save("openai", "m", KEY)
    assert str(own_ai._path()) in where
    assert from_settings().complete("s", "p") == "2, 1"


# ---------------- the questions ----------------

def answers(*given):
    it = iter(given)
    return lambda prompt="": next(it)


@pytest.mark.parametrize("given,key", [(("",), ""), (("1",), "")])
def test_skipping_changes_nothing(given, key, capsys):
    assert setup(ask=answers(*given), ask_key=answers(key)) == 0
    assert "Nothing changed" in capsys.readouterr().out and not own_ai._path().exists()


def test_ctrl_c_changes_nothing():
    def stop(prompt=""):
        raise KeyboardInterrupt
    assert setup(ask=stop) == 0 and not own_ai._path().exists()


@pytest.mark.parametrize("number,provider", [("1", "openai"), ("2", "anthropic"), ("3", "gemini")])
def test_setup_then_every_catalog_uses_it(server, capsys, number, provider):
    assert setup(ask=answers(number, ""), ask_key=answers(KEY)) == 0      # Enter takes the suggested small model
    out = capsys.readouterr().out
    assert KEY not in out and f"{provider}:small-mini" in out and "small-mini-tts" not in out
    assert Catalog().ai.name == f"{provider}:small-mini"
    assert setup(off=True) == 0 and Catalog().ai is None


def test_setup_with_the_key_already_in_the_environment_stores_no_key(server, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    assert setup(ask=answers("1", ""), ask_key=answers("")) == 0
    assert KEY not in own_ai._path().read_text("utf-8")
    assert Catalog().ai.complete("s", "p") == "2, 1"


def test_a_refused_key_is_not_saved(server, capsys):
    server.status = 401
    assert setup(ask=answers("1", "m"), ask_key=answers(KEY)) == 1
    got = capsys.readouterr()
    assert KEY not in got.out + got.err and "did not accept the key" in got.err and not own_ai._path().exists()


def test_a_local_model_needs_no_key(server):
    assert setup(ask=answers("4", server.url, "small-mini"), ask_key=answers("")) == 0
    assert Catalog().ai.complete("s", "p") == "2, 1"
    assert "Authorization" not in server.seen[-1][1]


def test_without_a_terminal_it_says_what_to_do(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    from schemagate.cli import main
    assert main(["setup"]) == 2 and "SCHEMAGATE_AI_MODEL" in capsys.readouterr().err
    assert main(["setup", "--show"]) == 0
