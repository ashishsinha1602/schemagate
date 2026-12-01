"""Reserved picks may not displace the best-ranked pick when the budget is small.

`select` gives one slot to the body channel's best hit and up to three to coverage. Each is
budget-neutral: on a full budget it displaces the weakest ranked pick. With `top_k=1` the weakest
ranked pick was the best one, so the answer was the body channel's favourite, not the fused ranking's
first. `Catalog.reserved_share` caps what reserved picks may take.
"""
from schemagate import Catalog, Column, ObjectDoc


def _catalog():
    def table(name, cols):
        return ObjectDoc(name=name, schema="shop", kind="TABLE", columns=[Column(c, "TEXT") for c in cols])

    docs = [
        table("orders", ["id", "total"]),
        # Named by nothing in the question, but its column names repeat the question's words:
        # the body channel (name + column names, summed) ranks it first.
        table("events", ["shipment", "tracking", "carrier", "delivery", "status"]),
    ]
    docs += [table(f"filler_{i}", ["id", f"value_{i}", "note"]) for i in range(20)]
    cat = Catalog(name="shop")
    cat.add_all(docs)
    return cat.index()


QUESTION = "orders shipment tracking carrier delivery status"


def _first(cat, **kw):
    return [s.doc.name for s in cat.select(QUESTION, expand_fks=False, **kw).hits]


def test_top_k_1_returns_the_best_ranked_table():
    cat = _catalog()
    ranked_first = _first(cat, top_k=10)[0]
    assert ranked_first == "orders"              # the question names it
    assert _first(cat, top_k=1) == ["orders"]


def test_the_old_behaviour_is_one_setting_away():
    cat = _catalog()
    cat.reserved_share = 1.0
    assert _first(cat, top_k=1) == ["events"]    # the body channel's slot displaced the only pick


def test_a_normal_budget_still_gets_its_reserved_picks():
    cat = _catalog()
    names = _first(cat, top_k=6)
    assert len(names) == 6
    assert "orders" in names and "events" in names


def test_top_k_1_matches_the_head_of_a_longer_selection_for_any_question():
    cat = _catalog()
    for q in ("status of deliveries", "carrier tracking", "total per order", "note values", "shipment"):
        head = [s.doc.name for s in cat.select(q, top_k=10, expand_fks=False).hits][:1]
        one = [s.doc.name for s in cat.select(q, top_k=1, expand_fks=False).hits]
        assert one == head, q
