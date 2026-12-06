"""Answer receipts: what a caller is handed, and what an auditor can prove with it.

With a signing key the server gives every `run_query` answer a receipt: the audit record's place in the chain,
its hash, the key, and a nonce. Whoever holds the answer, the log and the public key can show that this
principal, with these roles, ran this SQL and got exactly these rows. Each test below is one thing that must
hold, or one lie the check must catch.
"""
import json

import pytest

pytest.importorskip("cryptography.hazmat.primitives.asymmetric.mldsa")
pytest.importorskip("mcp")

from schemagate import cli, pq  # noqa: E402
from schemagate import mcp_server as ms  # noqa: E402
from schemagate.audit import AuditLog  # noqa: E402


@pytest.fixture()
def signed(tmp_path, monkeypatch):
    priv, pub = pq.generate_keypair(tmp_path / "keys")
    log = tmp_path / "audit.jsonl"
    monkeypatch.setattr(ms, "_AUDIT", AuditLog(log, signer=pq.load_signer(priv)))
    return log, pq.load_verifier(pub), pub


def _answer(rows=None, **more):
    out = {"sql": "SELECT name, owed FROM v_customer_balance", "columns": ["name", "owed"],
           "rows": rows if rows is not None else [["Acme", 350.5], ["Bolt", None]], "row_count": 2,
           "truncated": False, "principal": "okta:ana", "_tables": ["v_customer_balance"]}
    out.update(more)
    return out


def _call(result, tool="run_query"):
    args = {"sql": result.get("sql"), "principal": "okta:ana", "roles": ["sales"]}
    from schemagate.audit import summarize
    return ms._recorded(tool, summarize(tool, args, result), result)


def test_a_signed_answer_carries_a_short_receipt(signed):
    out = _call(_answer())
    r = out["receipt"]
    assert set(r) == {"seq", "hash", "key", "nonce"} and r["seq"] == 0 and len(r["hash"]) == 64
    assert len(json.dumps(r)) < 220, "the receipt rides in every answer a model reads: it has to stay small"
    assert "sig" not in json.dumps(out), "the signature is kilobytes; it stays in the log"


def test_without_a_signing_key_there_is_no_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(ms, "_AUDIT", AuditLog(tmp_path / "audit.jsonl"))
    assert "receipt" not in _call(_answer())


def test_the_log_holds_a_digest_and_never_the_rows_or_the_nonce(signed):
    log, *_ = signed
    out = _call(_answer())
    text = log.read_text("utf-8")
    rec = json.loads(text.splitlines()[0])
    assert len(rec["result_sha256"]) == 64
    assert "Acme" not in text and "350.5" not in text and out["receipt"]["nonce"] not in text


def test_the_receipt_checks_out_against_the_log(signed):
    log, verifier, _ = signed
    _call(_answer(rows=[["Zed", 1]]))                    # other traffic before and after
    out = _call(_answer())
    _call(_answer(rows=[["Yan", 2]]))
    saved = json.loads(json.dumps(out))                  # what a client keeps: the JSON it was sent
    res = pq.check_receipt(saved, [log], verifier)
    assert res["ok"] and res["result_checked"], res
    assert res["record"]["principal"] == "okta:ana" and res["record"]["roles"] == ["sales"]
    assert res["record"]["sql"].startswith("SELECT name") and res["record"]["row_count"] == 2


def test_changed_rows_are_caught(signed):
    log, verifier, _ = signed
    saved = json.loads(json.dumps(_call(_answer())))
    saved["rows"][0][1] = 9999                           # "the system told me they owed 9999"
    res = pq.check_receipt(saved, [log], verifier)
    assert not res["ok"] and "not the rows" in res["problems"][0]


def test_a_receipt_from_another_answer_is_caught(signed):
    log, verifier, _ = signed
    a = json.loads(json.dumps(_call(_answer())))
    b = json.loads(json.dumps(_call(_answer(rows=[["Other", 1]]))))
    a["receipt"] = b["receipt"]                          # pass one answer off under another's receipt
    assert not pq.check_receipt(a, [log], verifier)["ok"]


def test_an_edited_log_fails_the_receipt(signed):
    log, verifier, _ = signed
    saved = json.loads(json.dumps(_call(_answer())))
    rec = json.loads(log.read_text("utf-8").splitlines()[0])
    rec["principal"] = "okta:someone-else"               # rewrite who asked
    log.write_text(json.dumps(rec, separators=(",", ":")) + "\n", encoding="utf-8")
    res = pq.check_receipt(saved, [log], verifier)
    assert not res["ok"] and "does not verify" in res["problems"][0]


def test_a_receipt_the_log_never_issued_is_caught(signed):
    log, verifier, _ = signed
    saved = json.loads(json.dumps(_call(_answer())))
    saved["receipt"]["seq"] = 41
    assert "no signed record 41" in pq.check_receipt(saved, [log], verifier)["problems"][0]
    saved["receipt"]["seq"], saved["receipt"]["hash"] = 0, "0" * 64
    assert not pq.check_receipt(saved, [log], verifier)["ok"]


def test_a_refusal_gets_a_receipt_too(signed):
    log, verifier, _ = signed
    out = _call({"error": "refused: not a SELECT: 'DELETE'", "sql": "DELETE FROM t", "_refused_reason": "not-read-only"})
    assert "nonce" not in out["receipt"]                 # nothing was returned, so nothing to tie to
    res = pq.check_receipt(json.loads(json.dumps(out)), [log], verifier)
    assert res["ok"] and res["record"]["refused"] == "not-read-only" and res["result_checked"] is False


def test_dates_and_decimals_hash_the_way_the_client_receives_them(signed):
    import datetime, decimal
    log, verifier, _ = signed
    rows = [[decimal.Decimal("10.50"), datetime.datetime(2026, 12, 5, 9, 30), datetime.date(2026, 1, 2), "é"]]
    out = _call(_answer(rows=rows, columns=["a", "b", "c", "d"]))
    from pydantic_core import to_json
    received = json.loads(to_json(out, fallback=str))    # the transport's own serialiser
    assert pq.check_receipt(received, [log], verifier)["ok"]


def test_the_command_line_check(signed, tmp_path, capsys):
    log, _, pub = signed
    saved = tmp_path / "answer.json"
    out = json.loads(json.dumps(_call(_answer())))
    saved.write_text(json.dumps({"result": out}), encoding="utf-8")      # a saved MCP reply wraps the answer
    assert cli.main(["audit", "receipt", str(saved), str(log), "--public-key", str(pub)]) == 0
    text = capsys.readouterr().out
    assert "OK  record 0" in text and "okta:ana" in text and "these are the rows" in text
    out["rows"][0][0] = "Someone Else"
    saved.write_text(json.dumps(out), encoding="utf-8")
    assert cli.main(["audit", "receipt", str(saved), str(log), "--public-key", str(pub)]) == 1
    assert "FAILED" in capsys.readouterr().out
