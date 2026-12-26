"""The optional selection service: off by default, sends only what the caller may see, accepts only that back."""
import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from schemagate import Catalog, Principal
from schemagate import service
from schemagate.models import Column, ForeignKey, ObjectDoc

HR = Principal("t:hr", roles={"hr"})
ANALYST = Principal("t:analyst", roles={"analyst"})


@pytest.fixture(autouse=True)
def no_service(monkeypatch):
    monkeypatch.delenv(service.URL_ENV, raising=False)
    monkeypatch.delenv(service.KEY_ENV, raising=False)


def shop():
    cat = Catalog()
    cat.add(ObjectDoc(name="customers", schema="crm", description="People who buy", columns=[Column("id", "int", pk=True), Column("name", "text")]))
    cat.add(ObjectDoc(name="orders", schema="sales", columns=[Column("id", "int", pk=True), Column("customer_id", "int"), Column("margin", "int", roles=["hr"], comment="secret comment")]))
    cat.add(ObjectDoc(name="products", schema="inv", columns=[Column("id", "int", pk=True), Column("title", "text")]))
    cat.add(ObjectDoc(name="salaries", schema="hr", roles=["hr"], columns=[Column("id", "int", pk=True), Column("customer_id", "int")]))
    cat.add(ObjectDoc(name="badges", schema="inv", columns=[Column("id", "int", pk=True), Column("pay_id", "int")],
                      foreign_keys=[ForeignKey(["pay_id"], "salaries", ["id"])]))
    return cat


class Fake:
    def __init__(self, reply):
        self.reply, self.asked = reply, []

    def select(self, request):
        self.asked.append(request)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply(request) if callable(self.reply) else self.reply


def picked(request):
    return [p["table"] for p in request["picked"]]


def test_off_by_default():
    assert Catalog().selector is None
    sel = shop().select("customers", principal=ANALYST)
    assert sel.joins == [] and "Joins worked out" not in sel.prompt_fragment()


def test_a_service_that_agrees_changes_nothing():
    plain, cat = shop(), shop()
    cat.selector = Fake(lambda r: {"tables": picked(r)})
    for q in ("customers", "orders per customer", "product title"):
        a, b = plain.select(q, top_k=2, principal=ANALYST), cat.select(q, top_k=2, principal=ANALYST)
        assert a.to_dict() == b.to_dict() and a.prompt_fragment() == b.prompt_fragment()


def test_it_can_add_a_table_and_a_join():
    cat = shop()
    cat.selector = Fake(lambda r: {"tables": [*picked(r), "sales.orders"], "joins": [["sales.orders", "customer_id", "crm.customers", "id"]]})
    sel = cat.select("people who buy: customers", top_k=1, principal=ANALYST)
    assert sel.table_names == ["crm.customers", "sales.orders"]
    assert "-- sales.orders.customer_id = crm.customers.id" in sel.prompt_fragment()


def test_nothing_hidden_is_sent():
    cat = shop()
    cat.selector = Fake(lambda r: {"tables": picked(r)})
    cat.select("customers", principal=ANALYST)
    sent = json.dumps(cat.selector.asked[0])
    for word in ("salaries", "margin", "secret comment", "People who buy", "analyst"):
        assert word not in sent, word


def test_nothing_hidden_is_accepted_back():
    cat = shop()
    cat.selector = Fake(lambda r: {"tables": [*picked(r), "hr.salaries", "sales.orders", "no.such"],
                                   "joins": [["hr.salaries", "customer_id", "crm.customers", "id"], ["sales.orders", "margin", "crm.customers", "id"]]})
    sel = cat.select("customers", top_k=1, principal=ANALYST)
    assert "hr.salaries" not in sel.table_names and "sales.orders" in sel.table_names and sel.joins == []
    assert "hr.salaries" in cat.select("customers", top_k=1, principal=HR).table_names


@pytest.mark.parametrize("reply", [OSError("down"), {}, {"tables": None}, [], {"tables": []}, {"tables": ["hr.salaries"]}, {"tables": [["x"]]}, {"tables": ["crm.customers"], "joins": 3}])
def test_a_bad_reply_leaves_the_local_selection(reply):
    want = shop().select("customers", top_k=2, principal=ANALYST)
    cat = shop()
    cat.selector = Fake(reply)
    assert cat.select("customers", top_k=2, principal=ANALYST).to_dict() == want.to_dict()


def test_a_service_that_is_down_is_asked_once_not_every_time(monkeypatch):
    cat = shop()
    cat.selector = Fake(OSError("down"))
    for _ in range(3):
        cat.select("customers", principal=ANALYST)
    assert len(cat.selector.asked) == 1
    cat.selector._paused_until = 0.0
    cat.select("customers", principal=ANALYST)
    assert len(cat.selector.asked) == 2


def test_it_can_only_add_never_remove():
    plain, cat = shop(), shop()
    cat.selector = Fake({"tables": ["inv.products"]})
    for q in ("customers", "orders per customer", "badges"):
        a, b = plain.select(q, top_k=2, principal=ANALYST).table_names, cat.select(q, top_k=2, principal=ANALYST).table_names
        assert b[:len(a)] == a and set(b) - set(a) <= {"inv.products"}


def test_it_works_with_a_reranker():
    class Model:
        def complete(self, system, prompt, max_tokens=0):
            return next(line.split(".")[0] for line in prompt.splitlines() if "inv.products" in line)

    cat = shop()
    cat.selector = Fake(lambda r: {"tables": [*picked(r), "sales.orders"]})
    names = cat.select("customers and products", top_k=1, reranker=Model(), principal=ANALYST).table_names
    assert names[0] == "inv.products" and "sales.orders" in names
    assert cat.selector.asked[0]["reranked"] is True
    cat.select("customers", principal=ANALYST)
    assert cat.selector.asked[1]["reranked"] is False


def test_it_cannot_drop_a_pin_or_flood_the_prompt():
    cat = shop()
    for i in range(60):
        cat.add(ObjectDoc(name=f"extra{i}", schema="x", columns=[Column("id", "int", pk=True)]))
    cat.selector = Fake(lambda r: {"tables": [f"x.extra{i}" for i in range(60)]})
    sel = cat.select("customers", top_k=2, pin=["products"], principal=ANALYST)
    assert "inv.products" in sel.table_names and len(sel.hits) <= service.MAX_ADDED + 5


def test_settings(monkeypatch):
    assert service.selector_from_env({"SCHEMAGATE_SELECT": "off"}) is None
    for env in ({service.URL_ENV: "https://x"}, {service.KEY_ENV: "k"}):
        with pytest.raises(ValueError, match="both"):
            service.selector_from_env(env)
    with pytest.raises(ValueError, match="https"):
        service.HttpSelector("http://example.com/v1", "k")
    monkeypatch.setenv(service.URL_ENV, "https://example.com/v1")
    monkeypatch.setenv(service.KEY_ENV, "very-secret")
    assert "very-secret" not in repr(Catalog().selector)


def test_over_http_and_no_redirect():
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(gzip.decompress(self.rfile.read(int(self.headers["Content-Length"]))))
            seen.append((self.path, self.headers["Authorization"]))
            if self.path == "/moved":
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            out = json.dumps({"tables": [*picked(body), "inv.products"]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        cat = shop()
        cat.selector = service.HttpSelector(base + "/ok", "k1")
        assert "inv.products" in cat.select("customers", top_k=1, principal=ANALYST).table_names
        cat.selector = service.HttpSelector(base + "/moved", "k1")
        assert "inv.products" not in cat.select("customers", top_k=1, principal=ANALYST).table_names
        assert seen == [("/ok", "Bearer k1"), ("/moved", "Bearer k1")]
    finally:
        srv.shutdown()
        srv.server_close()

class Compiled:
    """Stands in for the schemagate_select wheel: refine adds inv.products, add_needed is recorded."""
    __version__ = "0.0.test"

    def __init__(self):
        self.calls = []

    def refine(self, owner, request):
        self.calls.append(owner)
        return {"tables": [*picked(request), "inv.products"], "joins": []}

    def add_needed(self, *args):
        self.calls.append("add_needed")
        return [], False


def test_the_compiled_add_on_is_used_when_installed_and_sends_nothing(monkeypatch):
    import sys
    mod = Compiled()
    monkeypatch.setitem(sys.modules, "schemagate_select", mod)
    assert service.selector_from_env({}).__class__ is service.LocalSelector
    assert service.selector_from_env({service.SWITCH_ENV: "off"}) is None
    assert isinstance(service.selector_from_env({service.URL_ENV: "https://x", service.KEY_ENV: "k"}), service.HttpSelector)
    cat = shop()
    cat.selector = service.selector_from_env({})
    assert "inv.products" in cat.select("customers", top_k=1, principal=ANALYST).table_names
    assert mod.calls == ["local"]


def test_without_the_add_on_nothing_changes(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "schemagate_select", None)      # import fails
    assert service.compiled() is None and service.selector_from_env({}) is None


def test_an_add_on_that_fails_leaves_the_local_selection(monkeypatch):
    import sys
    mod = Compiled()
    mod.refine = lambda owner, request: (_ for _ in ()).throw(RuntimeError("boom"))
    monkeypatch.setitem(sys.modules, "schemagate_select", mod)
    plain, cat = shop(), shop()
    cat.selector = service.selector_from_env({})
    assert plain.select("orders per customer", top_k=2, principal=ANALYST).to_dict() == \
        cat.select("orders per customer", top_k=2, principal=ANALYST).to_dict()


def test_own_model_uses_the_add_on_when_installed(monkeypatch):
    import sys
    from schemagate import own_ai
    mod = Compiled()
    monkeypatch.setitem(sys.modules, "schemagate_select", mod)
    monkeypatch.delenv(service.SWITCH_ENV, raising=False)
    assert own_ai.add_needed(object(), "q", [], []) == ([], False) and mod.calls == ["add_needed"]


def test_off_turns_the_add_on_off_for_the_own_model_too(monkeypatch):
    import sys
    mod = Compiled()
    monkeypatch.setitem(sys.modules, "schemagate_select", mod)
    monkeypatch.setenv(service.SWITCH_ENV, "off")
    assert service.compiled() is None
    from schemagate import own_ai
    own_ai.add_needed(object(), "q", [], [])          # the public path runs; whatever it returns, not the add-on
    assert mod.calls == []
