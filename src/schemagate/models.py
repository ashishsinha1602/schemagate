# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Core data types."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


def allowed(roles: Optional[List[str]], principal: Any) -> bool:
    """Whether ``principal`` may see something guarded by ``roles``.

    One function for objects and for columns, deliberately. Two copies of a
    visibility rule drift, and a drifted ACL is the failure this library
    exists to prevent -- so there is one rule and both callers use it.

    No roles means everyone: absence of a restriction is not a restriction.
    Roles with no principal means nobody, which is the important half. An
    anonymous caller failing open would hand every restricted column to the
    first request that forgot to say who it was for.
    """
    if not roles:
        return True
    if principal is None:
        return False
    return principal.has_any_role(frozenset(roles))


def _as_text(value: Any) -> Optional[str]:
    """Anything a schema source might hand us, as one line of text or None."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, (list, tuple, set)):
        joined = " ".join(t for t in (_as_text(v) for v in value) if t)
        return joined or None
    if isinstance(value, dict):
        joined = " ".join(t for t in (_as_text(v) for v in value.values()) if t)
        return joined or None
    return str(value)


def _identifiers(sql: str, limit: int = 1200) -> str:
    """Distinct identifiers from view SQL, keywords stripped."""
    import re
    kw = {"select", "from", "where", "join", "left", "right", "inner", "outer",
          "on", "group", "by", "order", "as", "and", "or", "not", "null", "case",
          "when", "then", "else", "end", "sum", "count", "avg", "min", "max",
          "distinct", "union", "all", "having", "with", "create", "view", "is",
          "substr", "cast", "coalesce", "asc", "desc", "limit", "cross", "full",
          "exists", "between", "like", "over", "partition", "rows", "range",
          "fetch", "first", "only", "top", "offset", "in", "any", "some",
          # functions: Oracle, Postgres, SQL Server, MySQL. Noise, not concepts.
          "nvl", "nvl2", "decode", "trunc", "sysdate", "systimestamp", "rownum",
          "rowid", "dual", "to_char", "to_date", "to_number", "add_months",
          "months_between", "listagg", "instr", "lpad", "rpad", "regexp_like",
          "regexp_substr", "nullif", "greatest", "least", "round", "floor",
          "ceil", "abs", "mod", "power", "sqrt", "upper", "lower", "initcap",
          "length", "replace", "concat", "date_trunc", "extract", "now",
          "current_date", "current_timestamp", "getdate", "dateadd", "datediff",
          "datepart", "isnull", "ifnull", "convert", "len", "charindex",
          "julianday", "strftime", "lag", "lead", "row_number", "rank",
          "dense_rank", "ntile", "first_value", "last_value", "string_agg",
          "group_concat", "array_agg", "unnest", "json_value", "json_query"}
    seen, out = set(), []
    for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", sql):
        t = tok.lower()
        if t in kw or len(t) < 3 or t in seen:
            continue
        seen.add(t)
        out.append(tok.replace("_", " "))
        out.append(tok)
    return " ".join(out)[:limit]


def _sentence(text: Optional[str]) -> Optional[str]:
    """The human sentence of a description, without the retrieval words
    a describer may have appended after ' | '."""
    if not text:
        return text
    return text.split(" | ", 1)[0].strip()


def _one_line(text: Optional[str]) -> Optional[str]:
    """Comments and hints go into ``-- ...`` lines. A newline inside one
    would put uncommented text into the DDL the model receives, and
    multi-line table comments are common in Oracle and PostgreSQL."""
    if not text:
        return text
    return " ".join(str(text).split())


@dataclass
class Column:
    name: str
    type: str
    nullable: bool = True
    comment: Optional[str] = None
    pk: bool = False
    #: Roles that may see this column. None means everyone, the same as on
    #: ObjectDoc. A column-level restriction is for the case where the table
    #: is the answer and one column in it is not: salary on an employee table,
    #: a national insurance number on a patient.
    roles: Optional[List[str]] = None
    #: The distinct values this column actually holds, when there are few
    #: enough to be worth saying. Empty unless reflection was asked to look:
    #: it is the one thing here that reads data rather than the catalog.
    #:
    #: This exists because of a specific wrong answer. A model was given
    #: `status VARCHAR(30)` and wrote `WHERE status = 'DENIED'`. The rows say
    #: `denied`. The query was correct in every way a schema can express and
    #: returned nothing, which is the worst kind of wrong -- it looks like an
    #: empty result, not a mistake. No model can guess the casing of a value
    #: it has never seen, so the fix is to stop asking it to.
    values: Optional[List[str]] = None
    #: How SQL must write this name when that differs from ``name``: ``"frpm"``
    #: for a case-sensitive Oracle column. Set by reflection, shown in the DDL.
    sql_name: Optional[str] = None

    @property
    def shown(self) -> str:
        return self.sql_name or self.name

    def render_parts(self) -> "tuple[str, str]":
        """``(declaration, note)`` -- kept apart so the caller can put the
        DDL's own comma between them.

        Joined into one string, the comma a column list needs lands *after*
        the comment, and `one of: 'Acme', 'Globex',` reads as a list that
        continues rather than one that ended. Every comment had the problem;
        value lists are just where it became obvious.
        """
        bits = [self.shown, self.type]
        if self.pk:
            bits.append("PK")
        if not self.nullable:
            bits.append("NOT NULL")
        notes = []
        if self.values:
            notes.append("one of: " + ", ".join(repr(v) for v in self.values))
            # The list alone is not enough when one value is stored in two
            # cases. Shown `'ACTIVE', 'Active'`, a model picks one, writes
            # `status = 'ACTIVE'`, and silently undercounts -- measured on a
            # live Oracle schema, both such questions were wrong until this
            # line said what to do instead.
            folded = [v.casefold() for v in self.values]
            if len(set(folded)) < len(folded):
                notes.append(f"same value stored in more than one case: "
                             f"compare with UPPER({self.shown})")
        comment = _one_line(self.comment)
        if comment:
            notes.append(comment)
        return " ".join(bits), "; ".join(notes)

    def render(self) -> str:
        decl, note = self.render_parts()
        return f"{decl}  -- {note}" if note else decl


@dataclass
class ForeignKey:
    columns: List[str]
    ref_table: str
    ref_columns: List[str] = field(default_factory=list)
    #: False when the database declared this constraint, True when it was read
    #: out of the naming convention instead. Kept apart so the DDL can say so:
    #: a model told `tenant_id -> tenants` as fact would write a join the
    #: database will not enforce, and sometimes that join is wrong.
    inferred: bool = False
    #: How SQL must write ``ref_table`` when that differs from it (see Column.sql_name).
    ref_sql_name: Optional[str] = None


#: The line a policied object's DDL carries (set by `schemagate.rls`). One
#: sentence, because it is in every prompt that shows the object.
POLICY_NOTE = ("rows are filtered per caller by a row-level policy; "
               "an empty result may be the filter, not an absence")


#: The kinds whose ``definition`` is a SELECT over other objects. A materialized view stores its rows
#: but is defined like a view, so lineage and the definition index treat it as one.
VIEW_KINDS = ("VIEW", "MATERIALIZED VIEW")


@dataclass
class ObjectDoc:
    """One catalog entry: a table, view, materialized view, or API endpoint."""
    name: str
    schema: Optional[str] = None
    kind: str = "TABLE"                       # TABLE | VIEW | MATERIALIZED VIEW | STREAMING TABLE | DYNAMIC TABLE | ENDPOINT
    description: Optional[str] = None         # generated
    hint: Optional[str] = None                # human, always wins
    columns: List[Column] = field(default_factory=list)
    foreign_keys: List[ForeignKey] = field(default_factory=list)
    row_estimate: Optional[int] = None
    definition: Optional[str] = None          # view SQL, if any
    roles: Optional[List[str]] = None         # None => visible to all
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def qname(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name

    @property
    def shown_qname(self) -> str:
        """``qname`` as SQL must write it: quoted where reflection said the name
        is case-sensitive or otherwise needs it (see Column.sql_name)."""
        name = self.extra.get("sql_name") or self.name
        schema = self.extra.get("sql_schema") or self.schema
        return f"{schema}.{name}" if schema else name

    def __post_init__(self) -> None:
        """Free text arrives from outside; make sure it is text.

        `description`, `hint` and a column's `comment` are filled from a data
        dictionary, a JSON catalog, or someone's own dict, and one of those
        will eventually hand over something that is not a string. Spider 2.0
        carries `description` as a list of lines for some tables, and that
        surfaced as

            TypeError: sequence item 2: expected str instance, list found

        raised from inside `index()`, naming neither the object nor the field.
        A catalog of 800 tables should not be unindexable because one of them
        described itself in a list, so it is coerced here -- once, at the
        boundary -- rather than guarded in every reader downstream.
        """
        self.description = _as_text(self.description)
        self.hint = _as_text(self.hint)
        for c in self.columns:
            c.comment = _as_text(c.comment)

    def embed_text(self) -> str:
        """The text that gets vectorised. Hint first: it carries the most signal."""
        parts = [self.name.replace("_", " "), self.name]
        if self.hint:
            parts.append(self.hint)
        if self.description:
            parts.append(self.description)
        parts.extend(c.name.replace("_", " ") for c in self.columns)
        parts.extend(c.comment for c in self.columns if c.comment)
        if self.definition:
            # A view's output columns hide the logic that makes it findable:
            # v_stock_shortfall exposes only 'shortfall', while 'reorder_point'
            # lives in the SELECT. Index the definition so the view is
            # retrievable by the concepts it computes over.
            parts.append(_identifiers(self.definition))
        return " \n".join(p for p in parts if p)

    def visible_columns(self, principal: Any = None) -> List[Column]:
        """The columns this caller may see, in declaration order."""
        return [c for c in self.columns if allowed(c.roles, principal)]

    def choose_columns(self, visible: List[Column], max_columns: int,
                       question: Optional[str] = None) -> List[Column]:
        """Which columns survive the budget, in declaration order.

        Without a question this is `visible[:max_columns]`, which is what it
        has always been. The problem with that as the only behaviour is that
        it is positional: on a 200-column fact table the column the question
        needs may be number 147 and is cut, while the prompt pays for 40
        nobody asked about. Truncation is not selection.

        Three rules, in order:

        * Keys are kept whatever the question. Dropping a primary or foreign
          key does not cost a column, it costs a join -- the model can no
          longer connect this table to the one it was expanded alongside, and
          an unjoinable table in the prompt is worse than a missing one.
        * Then by overlap with the question, over the column's name, its
          comment and any sampled values, which are the three places a
          column's meaning is written down. Name matches count double: a
          comment repeats the domain's vocabulary the way object descriptions
          do, and that is what diluted IDF on the 1,245-object schema.
        * Ties break on declaration order, so the result is deterministic for
          a given question and schema rather than dependent on dict order.

        Selection and rendering are separate on purpose: whatever is chosen
        comes back in declaration order, so the DDL still reads like the DDL.
        Reordering it would churn every prompt and buy nothing.
        """
        if len(visible) <= max_columns:
            return visible
        if not question:
            return visible[:max_columns]

        from .embedder import tokenize

        want = set(tokenize(question))
        if not want:
            return visible[:max_columns]

        key_cols = {c for fk in self.foreign_keys for c in fk.columns}
        ranked = []
        for position, col in enumerate(visible):
            is_key = bool(col.pk) or col.name in key_cols
            score = 2.0 * len(want & set(tokenize(col.name)))
            if col.comment:
                score += len(want & set(tokenize(col.comment)))
            if col.values:
                text = " ".join(str(v) for v in col.values)
                score += len(want & set(tokenize(text)))
            # not is_key: False sorts first, so keys lead. -score: descending.
            ranked.append((not is_key, -score, position, col))

        chosen = sorted(ranked)[:max_columns]
        return [entry[3] for entry in sorted(chosen, key=lambda e: e[2])]

    def render_ddl(self, max_columns: int = 40, principal: Any = None,
                   question: Optional[str] = None,
                   ref_visible: Optional[Callable[[str], bool]] = None) -> str:
        """The DDL for this object as one caller may see it.

        A restricted column is absent -- not masked, not renamed, no REDACTED
        placeholder. The name is itself the disclosure: `ssn REDACTED` tells a
        model the table holds one, and a model that knows a column exists can
        ask about it, join on it, or mention it in an explanation. A name that
        was never in the prompt cannot be referenced.

        ``question`` only decides *which* columns are kept when there are more
        than ``max_columns``; it can never add one, and it is applied after
        ``visible_columns``, so it cannot reach a column this caller may not
        see. Omit it and the behaviour is exactly what it was.

        ``ref_visible`` says whether this caller may see a foreign key's target
        (``Catalog._ref_visible``). The object alone cannot know, and an FK line
        to a hidden table names that table. Every catalog path passes it.
        """
        head = f"{self.kind} {self.shown_qname}"
        note = _one_line(self.hint or _sentence(self.description))
        lines = [f"-- {note}" if note else "", head + " ("]
        if self.extra.get("row_policy"):
            # A model told nothing reports an empty result as "there are no
            # such rows"; told this, it can say the filter may be the reason.
            lines.insert(1, f"-- {POLICY_NOTE}")
        visible = self.visible_columns(principal)
        cols = self.choose_columns(visible, max_columns, question)
        for c in cols:
            decl, note = c.render_parts()
            # Comma first, then the comment. The other order hands the list's
            # last value a trailing comma it does not own.
            lines.append(f"  {decl},  -- {note}" if note else f"  {decl},")
        if len(visible) > len(cols):
            # Say which kind of omission it was. "the rest" after a positional
            # cut and "the least relevant" after a ranked one are different
            # claims, and a reader who cannot tell them apart cannot tell
            # whether the column they wanted was considered.
            how = " (least relevant to the question)" if question else ""
            lines.append(
                f"  -- ...{len(visible) - len(cols)} more columns{how}")
        # The last column carries no comma. With the comma now before the
        # comment it is no longer the last character, so trim it where it is.
        if lines[-1].endswith(","):
            lines[-1] = lines[-1][:-1]
        elif "  -- " in lines[-1]:
            decl, _, note = lines[-1].partition("  -- ")
            lines[-1] = f"{decl.rstrip().rstrip(',')}  -- {note}"
        lines.append(")")
        # A foreign-key line names its columns, so it puts back the exact
        # identifier the loop above just withheld. Drop any line that does.
        shown = {c.name: c.shown for c in visible}
        own = self.extra.get("sql_name") or self.name
        for fk in self.foreign_keys:
            if all(c in shown for c in fk.columns) and (ref_visible is None or ref_visible(fk.ref_table)):
                note = "  (inferred from the column name, not declared)" if fk.inferred else ""
                lines.append(
                    f"-- FK {own}({','.join(shown[c] for c in fk.columns)}) -> "
                    f"{fk.ref_sql_name or fk.ref_table}{note}")
        return "\n".join(line for line in lines if line)


@dataclass
class Scored:
    doc: ObjectDoc
    score: float
    #: Why this object was selected. `hybrid` means both the vector and the
    #: lexical index ranked it, which is the strongest signal available and
    #: was missing from this list for long enough that `Selection.explain()`
    #: printed a value the type said could not occur. `covers` went the same
    #: way: the coverage pass has written it since 5199001 and this line did
    #: not say so. The list is checked against the code in test_selection_record.
    reason: str = "vector"     # hybrid | vector | lexical | fk | pinned | covers | term | model


#: The first line of a fragment rendered for a caller who cannot see everything. It names nothing
#: withheld. Worded exactly as measured on the RBAC Text-to-SQL benchmark (benchmarks/rbac_text2sql.py).
RESTRICTED_NOTICE = (
    "-- This caller may read only part of this database: some tables and columns are not shown. "
    "Answer only if the tables and columns below directly hold what the question asks for. If it "
    "would need data that is not shown, reply INSUFFICIENT; do not approximate it from other columns.")


@dataclass
class Selection:
    """Result of Catalog.select()."""
    question: str
    hits: List[Scored]
    total_objects: int = 0
    #: Who this selection was made for. Carried on the result rather than
    #: passed to `prompt_fragment` by the caller, because the fragment and the
    #: audit record must describe the same caller -- a selection rendered for
    #: someone other than the principal it was scored for is a hole.
    principal: Any = None
    #: What the business words in the question mean, from the catalog's
    #: ontology: one ``-- concept: table.column; only where ...`` line each.
    #: Already filtered for this caller -- a line that would name a table or
    #: column the caller may not see is never here.
    meanings: List[str] = field(default_factory=list)
    #: True when this caller cannot see some table or column of the catalog. The fragment then
    #: says so -- that something is withheld, not what -- so a model given a partial schema
    #: declines a question that needs the rest instead of approximating it from what is left.
    restricted: bool = False
    #: Business rules for this question and caller (see ``schemagate.rules``), one ``- title: text``
    #: line each. Empty unless the catalog has rules, and then the fragment is unchanged.
    rules: List[str] = field(default_factory=list)
    #: Whether this caller may see a foreign key's target, so the fragment
    #: does not name a hidden table through an FK line. Set by Catalog.select.
    ref_visible: Optional[Callable[[str], bool]] = None
    #: Joins between the selected tables that the database does not declare, from the optional
    #: selection service (``schemagate.service``). Empty without one, and then the fragment is unchanged.
    joins: List[str] = field(default_factory=list)

    @property
    def objects(self) -> List[ObjectDoc]:
        return [h.doc for h in self.hits]

    @property
    def object_list(self) -> List[Dict[str, str]]:
        """Shape accepted by Oracle Select AI SET_ATTRIBUTE object_list."""
        out = []
        for d in self.objects:
            e = {"name": d.name}
            if d.schema:
                e["owner"] = d.schema
            out.append(e)
        return out

    @property
    def table_names(self) -> List[str]:
        return [d.qname for d in self.objects]

    def prompt_fragment(self, max_columns: int = 40) -> str:
        """The question is passed down so a table wider than the budget keeps
        the columns this question needs rather than its first `max_columns`.
        It is the selection's own question, not a caller's argument, for the
        same reason `principal` is: the fragment and the audit record have to
        describe the same request."""
        ddl = "\n\n".join(
            d.render_ddl(max_columns, principal=self.principal,
                         question=self.question, ref_visible=self.ref_visible)
            for d in self.objects)
        body = ddl
        if self.joins:
            body = "-- Joins worked out from the names, not declared:\n" + "\n".join("-- " + j for j in self.joins) + "\n\n" + body
        if self.meanings:
            # Above the DDL, so the model reads what "revenue" means before it
            # reads the columns it might otherwise guess from.
            body = "-- What the business terms in this question mean:\n" + "\n".join(self.meanings) + "\n\n" + body
        if self.rules:
            body = "-- Business rules to follow:\n" + "\n".join("-- " + r for r in self.rules) + "\n\n" + body
        # Only above a schema: a caller shown nothing gets nothing, not a notice alone.
        return RESTRICTED_NOTICE + "\n" + body if self.restricted and body else body

    def to_dict(self) -> Dict[str, Any]:
        """A record of what was shown to whom, and what was held back.

        The thing an auditor asks for after the fact, and the thing that is
        impossible to reconstruct later: the catalog changes, roles change,
        and the question is gone. `columns_withheld` is the count, never the
        names -- a log that lists the columns it withheld has disclosed them
        to everyone who can read the log.
        """
        who = self.principal
        return {
            "question": self.question,
            "principal": getattr(who, "subject", None),
            "roles": sorted(getattr(who, "roles", None) or []),
            "total_objects": self.total_objects,
            "meanings": list(self.meanings),
            "hits": [{
                "object": h.doc.qname,
                "kind": h.doc.kind,
                "score": h.score,
                "reason": h.reason,
                "columns_shown": len(h.doc.visible_columns(who)),
                "columns_withheld": len(h.doc.columns) - len(h.doc.visible_columns(who)),
            } for h in self.hits],
        }

    def explain(self) -> str:
        """One line per selected object: score, why, name, and -- where any
        exist -- how many of its columns this caller did not get.

        The count, never the names, for the reason `to_dict` gives: naming a
        withheld column in a log discloses it to everyone who can read the
        log, and `explain()` output is pasted into issues and chat windows far
        more often than the JSON is. Rows with nothing withheld are left
        alone, so the annotation is visible when it matters instead of being
        noise on every line.
        """
        who = self.principal
        lines = []
        for h in self.hits:
            line = f"{h.score:6.3f}  {h.reason:8s}  {h.doc.qname}"
            withheld = len(h.doc.columns) - len(h.doc.visible_columns(who))
            if withheld:
                line += (f"   ({withheld} column{'' if withheld == 1 else 's'}"
                         f" withheld)")
            lines.append(line)
        return "\n".join(lines)

    def __len__(self) -> int:
        return len(self.hits)

    def __repr__(self) -> str:
        return f"<Selection {len(self.hits)}/{self.total_objects}: {self.table_names}>"
