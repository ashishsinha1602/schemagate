"""Shortened identifiers (`cust`, `qty`, `prdct`) are reached from the long words a question uses."""
from schemagate import Catalog
from schemagate.embedder import _ABBREVIATIONS, expand_abbreviations, tokenize
from schemagate.models import Column, ObjectDoc


def test_listed_shortenings_are_added_only_when_the_schema_has_them():
    toks = tokenize("quantity ordered by each customer")
    assert expand_abbreviations(toks, {"qty", "cust", "name"}) == ["qty", "cust"]
    assert expand_abbreviations(toks, {"name", "price"}) == []
    assert expand_abbreviations(toks, None) == []            # nothing confirms a guess without a vocabulary


def test_leading_consonants_are_recognised_from_four_letters():
    toks = tokenize("which players attend this school")
    # `pla` and `scho` carry a vowel; `sch` and `ply` are three letters, which fit too many words
    assert set(expand_abbreviations(toks, {"plyr", "schl", "pla", "scho", "sch", "ply"})) == {"plyr", "schl"}


def test_a_short_form_with_a_vowel_is_not_guessed():
    # `part` is a word, not a shortening of `partner`; only listed forms and bare consonants are added
    assert expand_abbreviations(tokenize("partner contracts"), {"part", "cont", "con"}) == []


def test_plural_question_words_reach_the_short_form():
    assert expand_abbreviations(tokenize("customers and their transactions"), {"cust", "txn"}) == ["cust", "txn"]


def test_attribute_and_aggregate_words_are_not_expanded():
    # "the number of ..." is in nearly every question and `num`, `nm`, `dt`, `cd` end columns on nearly
    # every table, so these would point nowhere (and cost recall on a real warehouse)
    toks = tokenize("the total number of names by date and status code")
    assert expand_abbreviations(toks, {"tot", "num", "nbr", "nm", "dt", "stat", "cd"}) == []
    for word in ("number", "name", "date", "code", "total", "count", "description", "status", "year"):
        assert word not in _ABBREVIATIONS


def test_only_long_word_to_short_form():
    assert expand_abbreviations(tokenize("qty per dept"), {"quantity", "department"}) == []


def test_the_index_stemmer_is_used_to_find_the_form():
    from schemagate.catalog import _stem
    assert _stem("trans") == "tran"
    assert expand_abbreviations(tokenize("transaction"), {"tran"}, stem=_stem) == ["tran"]


def test_words_already_in_the_question_are_not_repeated():
    assert expand_abbreviations(tokenize("cust customer"), {"cust", "customer"}) == []


def test_the_order_does_not_vary():
    toks = tokenize("customers accounts departments employees transactions products")
    vocab = {"cust", "acct", "dept", "emp", "txn", "prod", "prdct", "cstm", "dprt"}
    first = expand_abbreviations(toks, vocab)
    assert first == ["cstm", "cust", "acct", "dprt", "dept", "emp", "txn", "prdct", "prod"]
    assert all(expand_abbreviations(toks, vocab) == first for _ in range(5))


def _catalog():
    def table(name, *cols):
        return ObjectDoc(name=name, columns=[Column("ID", "NUMBER", pk=True)] + [Column(c, "VARCHAR") for c in cols])
    cat = Catalog()
    # five pairs that share their one spelled-out column, so only the shortened name can tell them apart
    for d in (table("CUST_MSTR", "REGION"), table("SUPP_MSTR", "REGION"),
              table("ORD_HDR", "CURRENCY"), table("INV_HDR", "CURRENCY"),
              table("PRDCT", "COLOUR"), table("PKG", "COLOUR"),
              table("WHSE", "CITY"), table("STORE", "CITY"),
              table("EMP", "SALARY"), table("CNTRCTR", "SALARY")):
        cat.add(d)
    cat.index()
    return cat


def test_selection_tells_abbreviated_tables_apart():
    cat = _catalog()

    def first(question):
        return cat.select(question, top_k=1, expand_fks=False).table_names[0].split(".")[-1]

    assert first("customers in each region") == "CUST_MSTR"
    assert first("suppliers in each region") == "SUPP_MSTR"
    assert first("orders by currency") == "ORD_HDR"
    assert first("invoices by currency") == "INV_HDR"
    assert first("products of each colour") == "PRDCT"
    assert first("warehouses in this city") == "WHSE"
    assert first("salary of every employee") == "EMP"
    assert first("salary of every contractor") == "CNTRCTR"


def test_a_short_form_alone_is_enough_for_a_field_to_be_heard():
    # no word of "our products" is in the schema, only the short form `prdct`: the name field must
    # still speak, or a table reachable only through its shortened name is never ranked by name
    from schemagate.catalog import _abstains
    cat = _catalog()
    assert not _abstains(cat._bm25_name, "our products")
    assert _abstains(cat._bm25_name, "something unrelated entirely")
    assert cat.select("our products", top_k=1, expand_fks=False).table_names[0].split(".")[-1] == "PRDCT"


def test_properties_hold_on_random_input():
    import random
    from schemagate.catalog import _stem
    rng = random.Random(20261205)
    words = list(_ABBREVIATIONS) + ["customers", "players", "schools", "théâtre", "straße", "数据", "a", "", "x1", "ab_c",
                                    "partner", "information", "q" * 300, "naïve", "ORDERS".lower(), "boxes", "categories"]
    shorts = [s for v in _ABBREVIATIONS.values() for s in v] + ["cstm", "plyr", "schl", "prdct", "tran", "strs", "bxs"]
    for _ in range(400):
        toks = [rng.choice(words) for _ in range(rng.randint(0, 9))]
        vocab = set(rng.sample(shorts, rng.randint(0, len(shorts)))) | set(rng.sample(words, 3))
        for stem in (None, _stem):
            out = expand_abbreviations(toks, vocab, stem=stem)
            assert out == expand_abbreviations(list(toks), set(vocab), stem=stem)      # same input, same output
            assert len(out) == len(set(out))                                           # no repeats
            assert all(o in vocab for o in out)                                        # only what the index has
            assert not set(out) & set(toks)                                            # nothing the question said
            assert all(o.isascii() and o.isalpha() for o in out)


def test_non_words_and_other_scripts_are_left_alone():
    assert expand_abbreviations(["", "42", "x1", "数据", "数"], {"cust", "42", "x1"}) == []
    assert expand_abbreviations(tokenize("Kunden und Aufträge"), {"knd", "kndn", "ftrg"}) == ["kndn"]


def test_the_table_is_well_formed():
    for full, shorts in _ABBREVIATIONS.items():
        assert full.isalpha() and full.islower() and len(full) >= 4, full
        assert isinstance(shorts, tuple) and shorts, full
        for s in shorts:
            assert s.isalpha() and s.islower() and 2 <= len(s) < len(full), (full, s)


def test_no_short_form_stands_for_two_words():
    """`inv` is inventory in one schema and invoice in the next: a question about invoices pulled the inventory
    tables in (measured on the README bench: 818 -> 825 average tokens, two wrong tables). A short form is listed
    for one word only; the consonant skeleton (invoice -> invc) still reaches the unambiguous spellings."""
    owner = {}
    for word, shorts in _ABBREVIATIONS.items():
        for s in shorts:
            assert owner.setdefault(s, word) == word, "%r is listed for %r and %r" % (s, owner[s], word)
    assert expand_abbreviations(["invoice"], {"inv", "invc"}) == ["invc"]
    assert expand_abbreviations(["inventory"], {"inv", "invt"}) == ["invt"]
