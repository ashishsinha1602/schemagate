/* schemagate selector, JavaScript port.
 *
 * A faithful port of schemagate.catalog / schemagate.embedder / schemagate.models so the
 * Studio can run selection in the browser with no server. Same tokeniser,
 * same BM25 constants, same blake2b-bucketed hashing embedder, same RRF
 * fusion, same shadow demotion, same FK expansion, same scoping.
 *
 * tests/test_js_parity.py runs this file under Node against the same
 * schemas and questions as the Python library and asserts the rankings
 * are identical. If you change the Python ranking, that test tells you
 * to change this too.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    let b;
    try { b = require("blakejs"); }            // npm install, if present
    catch (e) { b = require("./blake2b.browser.js"); }  // bundled copy: no install needed
    module.exports = factory(b);
  }
  else root.schemagate = factory(root.blakejs);
})(typeof self !== "undefined" ? self : this, function (blakejs) {
  "use strict";

  // The rank-fusion constant, the twin of catalog.py's _RRF_K: 10, not the
  // textbook 60, so that first place in one channel outweighs mere presence
  // in three others (the reasoning is in catalog.py).
  const RRF_K = 10;
  // A field abstains when the best query term it knows is less informative
  // than this (catalog.py's ABSTAIN_MIN_IDF).
  const ABSTAIN_MIN_IDF = 0.1;

  // FIX A of two, the twin of _competition_rank in catalog.py. Every ranked
  // list feeding rank fusion used to be positional -- sorted by score, then
  // numbered 0,1,2,... -- so two objects with identical scores were handed
  // different ranks purely by where they sat in the sort, which is the order
  // the schema was read in. Tied items now share the first rank of their
  // group, and the qname breaks the sort so the group boundaries themselves
  // do not depend on insertion order.
  function competitionRank(pairs) {
    const ordered = pairs.slice().sort(
      (a, b) => (b[1] - a[1]) || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
    const m = new Map();
    let lastScore = null, lastRank = 0;
    ordered.forEach(([q, s], i) => {
      if (lastScore !== null && s === lastScore) { m.set(q, lastRank); }
      else { m.set(q, i); lastRank = i; lastScore = s; }
    });
    return m;
  }
  const SHADOW_PENALTY = 0.5;
  const STANDALONE_SHADOW = /_(?:bak|bkp|backup)(?:_?\d{4}_?\d{2}_?\d{2}|_\d{6,8})?$/i;
  const PARTITION = /_(?:p\d+|\d{4}(?:_?\d{2}){0,2}|y\d{4}(?:m\d{2})?(?:d\d{2})?)$/i;
  const SHADOW_SUFFIXES = ["_bkp", "_backup", "_bak", "_old", "_tmp", "_temp", "_new", "_copy",
    "_archive", "_arch", "_hist", "_stg", "_staging", "_v1", "_v2", "_v3",
    "_prev", "_orig"];
  const SHADOW_PREFIXES = ["stg_", "staging_", "tmp_", "temp_", "bkp_", "backup_", "old_",
    "copy_", "scratch_", "wip_"];
  const LAYER_PREFIXES = ["dim_", "fact_", "fct_", "f_", "d_", "v_", "vw_", "view_",
    "bridge_", "br_", "tbl_", "t_", "agg_", "mv_"];

  // ---------------- tokenize (schemagate.embedder.tokenize) ----------------
  const CJK = [[0x3040, 0x30FF], [0x3400, 0x4DBF], [0x4E00, 0x9FFF], [0xAC00, 0xD7AF], [0xF900, 0xFAFF]];
  const WORD = /[\p{L}\p{N}]+/gu;
  const isCjk = (ch) => { const p = ch.codePointAt(0); return CJK.some(([a, b]) => p >= a && p <= b); };
  const isAscii = (s) => /^[\x00-\x7f]*$/.test(s);
  const FOLD = [["ß", "ss"], ["ø", "o"], ["æ", "ae"], ["đ", "d"], ["ł", "l"]];
  function fold(tok) {
    if (isAscii(tok)) return tok;
    for (const [a, b] of FOLD) tok = tok.split(a).join(b);
    return tok.normalize("NFKD").replace(/\p{M}/gu, "");
  }
  // Ports of embedder.expand_joins and catalog._stem / _BOOST_STOP. The
  // Python side is the source of truth; tests/test_js_parity.py asserts the
  // two rank identically on the same fixtures, which is what caught this
  // file being left behind when the scoring changed.
  const BOOST_STOP = new Set("of by as at in on to for and or per the a an is are was".split(" "));
  // Endings whose plural really takes "-es", so the "e" belongs to the suffix
  // and not to the word: box -> boxes, match -> matches, dish -> dishes.
  // Everywhere else the singular already ends in "e" and only the "s" goes:
  // invoice -> invoices, note -> notes, employee -> employees. Stripping both
  // letters unconditionally meant `invoices` stemmed to `invoic` while
  // `invoice` stayed put, so the two never met on the lexical channel.
  const ES_PLURAL = ["s", "x", "z", "ch", "sh"];
  function stemToken(t) {
    if (t.length > 4 && t.endsWith("ies")) return t.slice(0, -3) + "y";
    if (t.length > 4 && t.endsWith("es") && !t.endsWith("ses")) {
      const base = t.slice(0, -2);
      return ES_PLURAL.some((e) => base.endsWith(e)) ? base : t.slice(0, -1);
    }
    if (t.length > 3 && t.endsWith("s") && !t.endsWith("ss")) return t.slice(0, -1);
    return t;
  }
  function expandAcronyms(tokens, vocab, maxRun = 5) {
    const out = [], words = tokens.filter((t) => /^[a-z]+$/.test(t));
    for (let n = 2; n <= maxRun; n++)
      for (let i = 0; i + n <= words.length; i++) {
        const acro = words.slice(i, i + n).map((w) => w[0]).join("");
        if (acro.length >= 2 && (!vocab || vocab.has(acro)) && !out.includes(acro)) out.push(acro);
      }
    return out;
  }
  // embedder.py's _ABBREVIATIONS and expand_abbreviations: the shortened spellings of the question's words
  // (`cust`, `qty`, `prdct`) that the index actually contains. Same table, same order, same rules.
  const ABBREVIATIONS = {
    account: ["acct", "acc"], address: ["addr", "adr"], administrator: ["admin"], amount: ["amt"],
    application: ["app", "appl"], attribute: ["attr"], balance: ["bal"], business: ["biz", "bus"],
    category: ["cat", "ctgy", "categ"], certificate: ["cert"], claim: ["clm"], company: ["comp", "cmpy"],
    configuration: ["cfg", "config", "conf"], contract: ["ctr", "cntrct"], country: ["ctry", "cntry"],
    currency: ["curr", "ccy"], customer: ["cust"], department: ["dept", "dpt"], destination: ["dest", "dst"],
    diagnosis: ["dx", "diag"], division: ["div"], document: ["doc"], effective: ["eff"],
    employee: ["emp", "empl"], environment: ["env"], event: ["evt"],
    expiration: ["expr"], frequency: ["freq"], indicator: ["ind"], inventory: ["invt"],
    language: ["lang"], location: ["loc"], maintenance: ["maint"], manager: ["mgr"],
    manufacturer: ["mfr", "mfg"], material: ["matl", "mat"], member: ["mbr", "mem"], message: ["msg"],
    operation: ["op", "oper"], order: ["ord"], organization: ["org"], parameter: ["param", "parm"],
    patient: ["pat", "pt"], payment: ["pmt", "pymt"], phone: ["ph"], policy: ["pol"], position: ["pos"],
    premium: ["prem"], previous: ["prev"], price: ["prc"], procedure: ["proc", "px"], product: ["prod"],
    project: ["proj", "prj"], provider: ["prov"], purchase: ["purch", "po"], quantity: ["qty", "qnty"],
    received: ["rcvd", "recv"], reference: ["ref"], request: ["req"], response: ["resp", "rsp"],
    revenue: ["rev"], salary: ["sal"], segment: ["seg"], sequence: ["seq"], service: ["svc"],
    specification: ["spec"], statistics: ["stats", "stat"], student: ["stu"], supplier: ["supp"],
    telephone: ["tel"], temperature: ["temp"], transaction: ["txn", "trx", "tran", "trans"],
    translation: ["xlat"], user: ["usr"], vendor: ["vend"], warehouse: ["whse", "wh"],
  };
  const hasOwn = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  function skeleton(word) { return word.slice(0, 1) + word.slice(1).replace(/[aeiou]/g, ""); }
  function singular(word) {
    if (word.length > 4 && word.endsWith("ies")) return word.slice(0, -3) + "y";
    if (word.length > 3 && word.endsWith("s") && !word.endsWith("ss")) return word.slice(0, -1);
    return word;
  }
  function expandAbbreviations(tokens, vocab, stem) {
    if (!vocab || !vocab.size) return [];
    const out = [];
    const keep = (form) => {
      for (const f of (stem ? [form, stem(form)] : [form]))
        if (vocab.has(f) && !out.includes(f) && !tokens.includes(f)) { out.push(f); return; }
    };
    for (const tok of tokens) {
      if (!/^\p{L}+$/u.test(tok)) continue;
      for (const word of new Set([tok, singular(tok)])) {
        if (hasOwn(ABBREVIATIONS, word)) for (const s of ABBREVIATIONS[word]) keep(s);
        if (word.length < 6) continue;
        const sk = skeleton(word);
        for (let n = 4; n <= Math.min(sk.length, word.length - 2); n++) keep(sk.slice(0, n));
      }
    }
    return out;
  }
  function expandJoins(tokens, vocab, maxLen = 14) {
    const out = tokens.slice();
    for (let i = 0; i + 1 < tokens.length; i++) {
      const a = tokens[i], b = tokens[i + 1];
      if (!/^[a-z]+$/.test(a) || !/^[a-z]+$/.test(b)) continue;
      if (a.length + b.length > maxLen) continue;
      const joined = a + b;
      if (!vocab || vocab.has(joined)) out.push(joined);
    }
    return out;
  }

  function tokenize(text) {
    text = text.replace(/(?<=[a-z0-9])(?=[A-Z])/g, " ");
    const out = [];
    for (const tok of (text.toLowerCase().match(WORD) || [])) {
      const chars = Array.from(tok);
      if (chars.some(isCjk)) {
        out.push(...chars);
        for (let i = 0; i < chars.length - 1; i++) out.push(chars[i] + chars[i + 1]);
        continue;
      }
      const f = fold(tok);
      if (f) out.push(f);
    }
    return out;
  }

  // ---------------- hashing embedder ----------------
  class HashingEmbedder {
    constructor(dim = 512, ngram = [3, 5], wordWeight = 2.0) {
      this.dim = dim; this.ngram = ngram; this.wordWeight = wordWeight;
      this.name = `hashing-${dim}-${ngram[0]}${ngram[1]}`;
    }
    _bucketAndSign(feature) {
      const h = blakejs.blake2b(new TextEncoder().encode(feature), null, 8);
      let n = 0n;
      for (let i = 0; i < 8; i++) n = (n << 8n) | BigInt(h[i]);
      const bucket = Number(n % BigInt(this.dim));
      const sign = ((n >> 63n) & 1n) === 1n ? 1.0 : -1.0;
      return [bucket, sign];
    }
    *_features(text) {
      const toks = tokenize(text);
      for (const t of toks) yield [`w:${t}`, this.wordWeight];
      const [lo, hi] = this.ngram;
      for (const t of toks) {
        const padded = Array.from(`^${t}$`);
        for (let n = lo; n <= hi; n++)
          for (let i = 0; i + n <= padded.length; i++) yield [`c:${padded.slice(i, i + n).join("")}`, 1.0];
      }
    }
    embed(texts) {
      return texts.map((text) => {
        const vec = new Array(this.dim).fill(0.0);
        const counts = new Map();
        for (const [feat, w] of this._features(text || "")) counts.set(feat, (counts.get(feat) || 0.0) + w);
        for (const [feat, c] of counts) {
          const [b, s] = this._bucketAndSign(feat);
          vec[b] += (1.0 + Math.log(c)) * s;
        }
        let n = 0.0; for (const v of vec) n += v * v; n = Math.sqrt(n);
        return n ? vec.map((v) => v / n) : vec;
      });
    }
  }
  function cosineDistance(a, b) { let s = 0.0; for (let i = 0; i < a.length; i++) s += a[i] * b[i]; return 1.0 - s; }

  // ---------------- models ----------------
  const KW = new Set(["select", "from", "where", "join", "left", "right", "inner", "outer",
    "on", "group", "by", "order", "as", "and", "or", "not", "null", "case",
    "when", "then", "else", "end", "sum", "count", "avg", "min", "max",
    "distinct", "union", "all", "having", "with", "create", "view", "is",
    "substr", "cast", "coalesce", "asc", "desc", "limit", "cross", "full",
    "exists", "between", "like", "over", "partition", "rows", "range",
    "fetch", "first", "only", "top", "offset", "in", "any", "some",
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
    "group_concat", "array_agg", "unnest", "json_value", "json_query"]);
  function identifiers(sql, limit = 1200) {
    const seen = new Set(), out = [];
    for (const tok of (sql.match(/[A-Za-z_][A-Za-z0-9_]*/g) || [])) {
      const t = tok.toLowerCase();
      if (KW.has(t) || t.length < 3 || seen.has(t)) continue;
      seen.add(t); out.push(tok.split("_").join(" ")); out.push(tok);
    }
    return out.join(" ").slice(0, limit);
  }
  function qname(d) { return d.schema ? `${d.schema}.${d.name}` : d.name; }
  const NAME_WEIGHT = 1.0, PROSE_WEIGHT = 1.0, NAMED_BOOST = 4.0;
  const COVERAGE_MIN_IDF = 2.0, COVERAGE_MAX = 3;
  // Twin of RESERVED_SHARE in catalog.py: reserved picks (body best, coverage) may take at most this share
  // of topK, so the first topK - floor(topK * share) ranked picks cannot be displaced.
  const RESERVED_SHARE = 0.5;
  // catalog.py's _names_something: a table holding a name a reader would show.
  const NAME_COLUMN = /(?:^|_)(?:name|title|label)$/i;
  const namesSomething = (d) => (d.columns || []).some((c) => NAME_COLUMN.test(c.name || ""));
  const JOIN_WEIGHT = 0.0, JOIN_WINDOW = 10;  // catalog.py's JOIN_WEIGHT (off by default), JOIN_WINDOW
  // How many distinct objects must point at something before the schema is
  // telling us it is a dimension. Mirrors catalog.py's _DIMENSION_IN_DEGREE.
  const DIMENSION_IN_DEGREE = 2;
  function nameText(d) {
    return [d.schema || "", d.name || "", (d.name || "").replace(/_/g, " ")].filter(Boolean).join(" ");
  }
  // Everything written about the object as a whole -- not the per-column
  // comments, exactly as catalog.py's _prose_text (the column channel reads those).
  function proseText(d) {
    return [d.hint || "", d.description || ""].filter(Boolean).join(" ");
  }
  // The body channel's text, catalog.py's _body_text: embedText without the
  // per-column comments, so one sentence does not vote three times.
  function bodyText(d) {
    const parts = [d.name.split("_").join(" "), d.name];
    if (d.hint) parts.push(d.hint);
    if (d.description) parts.push(d.description);
    for (const c of d.columns || []) parts.push(c.name.split("_").join(" "));
    if (d.definition) parts.push(identifiers(d.definition));
    return parts.filter(Boolean).join(" \n");
  }
  // One document per column, catalog.py's column channel: its name and its comment.
  function columnText(c) {
    return [c.name.split("_").join(" "), c.name, c.comment || ""].filter(Boolean).join(" ");
  }
  function embedText(d) {
    const parts = [d.name.split("_").join(" "), d.name];
    if (d.hint) parts.push(d.hint);
    if (d.description) parts.push(d.description);
    for (const c of d.columns) parts.push(c.name.split("_").join(" "));
    for (const c of d.columns) if (c.comment) parts.push(c.comment);
    if (d.definition) parts.push(identifiers(d.definition));
    return parts.filter(Boolean).join(" \n");
  }
  const oneLine = (t) => (t ? String(t).split(/\s+/).filter(Boolean).join(" ") : t);
  function renderColumn(c) {
    const bits = [c.name, c.type];
    if (c.pk) bits.push("PK");
    if (c.nullable === false) bits.push("NOT NULL");
    const s = bits.join(" ");
    const comment = oneLine(c.comment);
    return comment ? `${s}  -- ${comment}` : s;
  }
  function renderDdl(d, maxColumns = 40) {
    const note = oneLine(d.hint || d.description);
    const lines = [note ? `-- ${note}` : "", `${d.kind} ${qname(d)} (`];
    const cols = d.columns.slice(0, maxColumns);
    for (const c of cols) lines.push(`  ${renderColumn(c)},`);
    if (d.columns.length > maxColumns) lines.push(`  -- ...${d.columns.length - maxColumns} more columns`);
    if (lines[lines.length - 1].endsWith(",")) lines[lines.length - 1] = lines[lines.length - 1].slice(0, -1);
    lines.push(")");
    for (const fk of (d.foreign_keys || [])) lines.push(`-- FK ${d.name}(${fk.columns.join(",")}) -> ${fk.ref_table}`);
    return lines.filter(Boolean).join("\n");
  }

  // ---------------- BM25 ----------------
  class BM25 {
    constructor(docs, k1 = 1.4, b = 0.72) {
      this.k1 = k1; this.b = b;
      this.docs = docs.map((d) => tokenize(d).map(stemToken));
      this.len = this.docs.map((d) => d.length);
      this.avg = this.len.length ? this.len.reduce((a, x) => a + x, 0) / this.len.length : 0.0;
      this.tf = this.docs.map((d) => { const m = new Map(); for (const t of d) m.set(t, (m.get(t) || 0) + 1); return m; });
      const df = new Map();
      for (const d of this.docs) for (const t of new Set(d)) df.set(t, (df.get(t) || 0) + 1);
      const n = this.docs.length;
      this.idf = new Map(); for (const [t, c] of df) this.idf.set(t, Math.log(1 + (n - c + 0.5) / (c + 0.5)));
    }
    queryTerms(query) {
      const toks = tokenize(query);
      const q = expandJoins(toks).map(stemToken);
      for (const a of expandAcronyms(toks, this.idf)) if (!q.includes(a)) q.push(a);
      for (const a of expandAbbreviations(toks, this.idf, stemToken)) if (!q.includes(a)) q.push(a);
      return q;
    }
    // How much of the question each document accounts for, 0..1: its share
    // of the query's idf mass over the terms this field knows (catalog.py's
    // _BM25.explained).
    explained(query) {
      // Sorted, like catalog.py, so both sides add the same terms in the same order.
      const q = [...new Set(this.queryTerms(query))].sort();
      let total = 0.0;
      for (const t of q) total += this.idf.get(t) || 0.0;
      if (total <= 0) return this.tf.map(() => 0.0);
      return this.tf.map((tf) => {
        let m = 0.0;
        for (const t of q) if (this.idf.has(t) && tf.get(t)) m += this.idf.get(t);
        return m / total;
      });
    }
    scores(query) {
      const q = this.queryTerms(query);
      return this.tf.map((tf, i) => {
        let s = 0.0;
        for (const t of q) {
          const f = tf.get(t) || 0; if (!f) continue;
          const denom = f + this.k1 * (1 - this.b + this.b * this.len[i] / (this.avg || 1));
          s += (this.idf.get(t) || 0.0) * f * (this.k1 + 1) / denom;
        }
        return s;
      });
    }
  }
  function abstains(bm, question) {
    if (!bm || !bm.idf.size) return false;
    let best = 0.0;
    const toks = tokenize(question);
    for (const t of toks.map(stemToken).concat(expandAbbreviations(toks, bm.idf, stemToken))) {
      const v = bm.idf.get(t); if (v !== undefined && v > best) best = v;
    }
    return best < ABSTAIN_MIN_IDF;
  }
  // How much of its vote a lexical channel keeps per object (catalog.py's _share_vote).
  function shareVote(mode, shares, best) {
    if (mode === "channel") return () => best;
    if (mode === "relative") return (q) => (best ? (shares.get(q) || 0.0) / best : 0.0);
    return (q) => shares.get(q) || 0.0;
  }

  // ---------------- principal ----------------
  function principal(subject, roles) {
    if (!subject) return null;
    if (!/^[a-z0-9_-]+:[^\s]+$/i.test(subject)) throw new Error(`subject ${JSON.stringify(subject)} must be namespaced as '<source>:<id>'`);
    return { subject, roles: new Set(roles || []) };
  }

  // ---------------- catalog ----------------
  class Catalog {
    constructor(docs, opts = {}) {
      this.embedder = opts.embedder || new HashingEmbedder();
      this.docs = new Map();
      for (const d of docs) this.docs.set(qname(d), Object.assign({ columns: [], foreign_keys: [], roles: null }, d));
      this.shadowSuffixes = opts.shadowSuffixes || SHADOW_SUFFIXES;
      this.shadowPrefixes = opts.shadowPrefixes || SHADOW_PREFIXES;
      // The fusion knobs, the twins of Catalog.rrf_k, .lexical_confidence and .column_weight.
      this.rrfK = opts.rrfK ?? RRF_K;
      this.lexicalConfidence = opts.lexicalConfidence ?? "relative";
      this.columnWeight = opts.columnWeight ?? 1.0;
      // Twins of Catalog.join_weight and .join_window.
      this.joinWeight = opts.joinWeight ?? JOIN_WEIGHT;
      this.joinWindow = opts.joinWindow ?? JOIN_WINDOW;
      this.dims = null;
      this.stale = true;
    }
    hint(table, text) { for (const [q, d] of this.docs) if (q === table || d.name === table) { d.hint = text; this.stale = true; return; } throw new Error(`${table} not in catalog`); }
    restrict(table, roles) { for (const [q, d] of this.docs) if (q === table || d.name === table) { d.roles = [...roles]; return; } throw new Error(`${table} not in catalog`); }
    describe(map) { for (const [q, d] of this.docs) if (map[q] || map[d.name]) { d.description = map[q] || map[d.name]; this.stale = true; } }
    index() {
      this.order = [...this.docs.keys()];
      const texts = this.order.map((q) => embedText(this.docs.get(q)));
      // Vectors from `texts`; the body channel from its own text without the
      // column comments, as catalog.py does.
      this.bm25 = new BM25(this.order.map((q) => bodyText(this.docs.get(q))));
      // Fields, as in catalog.py: the name and the written prose each get
      // their own idf and their own length, so a long description cannot
      // drown the name and a weak catalogue cannot poison either.
      this.bm25Name = new BM25(this.order.map((q) => nameText(this.docs.get(q))));
      this.bm25Prose = new BM25(this.order.map((q) => proseText(this.docs.get(q))));
      // One document per column; an object is scored by its best column, never the sum.
      const colDocs = [], owners = [];
      this.order.forEach((q, i) => { for (const c of (this.docs.get(q).columns || [])) { colDocs.push(columnText(c)); owners.push(i); } });
      this.bm25Col = colDocs.length ? new BM25(colDocs) : null;
      this.colOwner = owners;
      this.shadows = this._findShadows();
      this.dims = null;           // recomputed on next request
      this.vecs = new Map(); const vs = this.embedder.embed(texts);
      this.order.forEach((q, i) => this.vecs.set(q, vs[i]));
      this.stale = false; return this;
    }
    // Objects the rest of the schema is *about*, and how many point at them.
    // Read off the join graph: two or more referrers and the schema is calling
    // it a dimension. Derived, never declared -- catalog.py's dimensions().
    dimensions() {
      if (this.stale || this.dims === null) {
        const counts = new Map();
        for (const [dq, doc] of this.docs) {
          const seen = new Set();
          for (const fk of (doc.foreign_keys || [])) {
            const ref = (fk.ref_table || "").toLowerCase();
            if (!ref || seen.has(ref)) continue;
            seen.add(ref);
            for (const [q, d] of this.docs)
              if ((d.name || "").toLowerCase() === ref && q !== dq) {
                counts.set(q, (counts.get(q) || 0) + 1); break;
              }
          }
        }
        this.dims = new Map();
        for (const [q, n] of counts) if (n >= DIMENSION_IN_DEGREE) this.dims.set(q, n);
      }
      return this.dims;
    }
    _findShadows() {
      const stemsOf = (n) => { const out = [n]; for (const p of LAYER_PREFIXES) if (n.startsWith(p) && n.length > p.length) { out.push(n.slice(p.length)); break; } const i = n.indexOf("_"); if (i > 0) { const tail = n.slice(i + 1); if (tail.length >= 4 && !out.includes(tail)) out.push(tail); } return out; };
      const bySchema = new Map(), stems = new Map();
      for (const [q, d] of this.docs) {
        const name = d.name.toLowerCase(), sch = d.schema || null;
        if (!bySchema.has(sch)) bySchema.set(sch, new Map()); bySchema.get(sch).set(name, q);
        if (!this.shadowPrefixes.some((p) => name.startsWith(p))) {
          if (!stems.has(sch)) stems.set(sch, new Map());
          for (const st of stemsOf(name)) if (!stems.get(sch).has(st)) stems.get(sch).set(st, q);
        }
      }
      const shadows = new Map();
      for (const [q, d] of this.docs) {
        const name = d.name.toLowerCase(), sch = d.schema || null;
        for (const suf of this.shadowSuffixes) if (name.endsWith(suf) && name.length > suf.length) {
          const base = bySchema.get(sch).get(name.slice(0, -suf.length));
          if (base && base !== q) { shadows.set(q, base); break; }
        }
        if (shadows.has(q)) continue;
        for (const pre of this.shadowPrefixes) if (name.startsWith(pre) && name.length > pre.length) {
          const base = (stems.get(sch) || new Map()).get(name.slice(pre.length));
          if (base && base !== q) { shadows.set(q, base); break; }
        }
      }
      // A backup is a backup with or without its original still present, and
      // a partition is a copy of its parent. Same rules as catalog.py.
      if (this.shadowSuffixes.length) {
        for (const [q, d] of this.docs) {
          if (shadows.has(q)) continue;
          const name = (d.name || "").toLowerCase(), sch = d.schema || null;
          // m.index > 0: the suffix must be a suffix *of* something. A table
          // named exactly `_backup` has an empty stem and used to be recorded
          // as a copy of itself. Same rule as catalog.py.
          const m = STANDALONE_SHADOW.exec(name);
          if (m && m.index > 0) { shadows.set(q, name.slice(0, m.index)); continue; }
          const p = PARTITION.exec(name);
          if (p) {
            const parent = (bySchema.get(sch) || new Map()).get(name.slice(0, p.index));
            if (parent && parent !== q && !shadows.has(parent)) shadows.set(q, parent);
          }
        }
      }
      return shadows;
    }
    _visible(d, who) { if (!d.roles || !d.roles.length) return true; if (!who) return false; return d.roles.some((r) => who.roles.has(r)); }
    // Twin of Catalog._join_lift: an object gains joinWeight times the summed
    // scores of its neighbours among the joinWindow best-ranked objects. Only
    // objects in `ranked`, which is already this caller's, and only declared
    // keys whose columns it may read.
    _joinLift(ranked, who) {
      const weight = this.joinWeight, window = this.joinWindow;
      if (!weight || window <= 0 || ranked.length < 2) return ranked;
      const score = new Map(ranked), top = new Map(ranked.slice(0, window));
      const byQname = new Map(), byName = new Map();
      for (const [q] of ranked) {
        byQname.set(q.toLowerCase(), q);
        const n = (this.docs.get(q).name || "").toLowerCase();
        if (!byName.has(n)) byName.set(n, []);
        byName.get(n).push(q);
      }
      const hiddenCols = new Map();
      const readable = (q, cols) => {
        if (!hiddenCols.has(q)) hiddenCols.set(q, new Set((this.docs.get(q).columns || [])
          .filter((c) => !this._visible(c, who)).map((c) => c.name.toLowerCase())));
        const h = hiddenCols.get(q);
        return !(h.size && (cols || []).some((c) => h.has((c || "").toLowerCase())));
      };
      const pairs = new Map();
      for (const a of score.keys()) {
        const doc = this.docs.get(a);
        for (const fk of (doc.foreign_keys || [])) {
          const ref = (fk.ref_table || "").toLowerCase();
          let targets;
          if (byQname.has(ref)) targets = [byQname.get(ref)];
          else {
            targets = byName.get(ref.split(".").pop()) || [];
            if (targets.length > 1) {
              const near = targets.filter((t) => (this.docs.get(t).schema ?? null) === (doc.schema ?? null));
              if (near.length) targets = near;
            }
          }
          for (const b of targets) {
            if (b === a || (!top.has(a) && !top.has(b))) continue;
            // A guessed key counts only where the query log backs it, and
            // the browser has no query log.
            if (fk.inferred) continue;
            if (!(readable(a, fk.columns) && readable(b, fk.ref_columns))) continue;
            const [x, y] = a < b ? [a, b] : [b, a];
            pairs.set(x + "\u0000" + y, [x, y]);
          }
        }
      }
      if (!pairs.size) return ranked;
      const lift = new Map();
      for (const key of [...pairs.keys()].sort()) {
        const [x, y] = pairs.get(key);
        if (top.has(x)) lift.set(y, (lift.get(y) || 0.0) + top.get(x));
        if (top.has(y)) lift.set(x, (lift.get(x) || 0.0) + top.get(y));
      }
      return ranked.map(([q, s]) => [q, s + weight * (lift.get(q) || 0.0)])
        .sort((a, b) => (b[1] - a[1]) || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
    }
    select(question, opts = {}) {
      const topK = opts.topK ?? 6, who = opts.principal ?? null, expandFks = opts.expandFks ?? true;
      const vw = opts.vectorWeight ?? 1.0, lw = opts.lexicalWeight ?? 0.5, pin = opts.pin || [];
      if (this.stale || !this.order) this.index();
      const allowed = this.order.filter((q) => this._visible(this.docs.get(q), who));
      const allowedSet = new Set(allowed);
      const vocab = this.bm25 ? this.bm25.idf : null;
      const baseToks = tokenize(question);
      const joins = expandJoins(baseToks, vocab).filter((t) => !baseToks.includes(t));
      const qvec = this.embedder.embed([question + (joins.length ? " " + joins.join(" ") : "")])[0];
      const hits = this.order.map((q) => ({ q, d: cosineDistance(qvec, this.vecs.get(q)) })).filter((h) => h.d <= 2.0);
      // FIX A/B twin of catalog.py. Ties on distance used to keep
      // insertion order, which is reflection order.
      hits.sort((a, b) => (a.d - b.d) || (a.q < b.q ? -1 : a.q > b.q ? 1 : 0));
      // Shared ranks for equal distances, as catalog.py's vec_rank (fix A).
      const vecRank = competitionRank(hits.filter((h) => allowedSet.has(h.q)).map((h) => [h.q, -h.d]));
      const rankOf = (bm) => {
        if (!bm || abstains(bm, question)) return new Map();
        const sc = bm.scores(question);
        const pairs = this.order.map((q, i) => [q, sc[i]]).filter(([q, v]) => allowedSet.has(q) && v > 0);
        return competitionRank(pairs);
      };
      const lexRank = rankOf(this.bm25);
      const nameRank = rankOf(this.bm25Name), proseRank = rankOf(this.bm25Prose);
      const K = this.rrfK;
      // Per-object vote multipliers (catalog.py's _confidence): how much of
      // the question each lexical match explains, against the channel's best.
      const confidence = (bm, ranked) => {
        if (this.lexicalConfidence === "none" || !bm || !ranked.size) return () => 1.0;
        const shares = bm.explained(question);
        const byQ = new Map(); this.order.forEach((q, i) => byQ.set(q, shares[i]));
        let best = 0.0; for (const q of ranked.keys()) best = Math.max(best, byQ.get(q) || 0.0);
        return shareVote(this.lexicalConfidence, byQ, best);
      };
      const lexConf = confidence(this.bm25, lexRank), nameConf = confidence(this.bm25Name, nameRank),
        proseConf = confidence(this.bm25Prose, proseRank);
      let colRank = new Map(), colConf = () => 1.0;
      if (this.columnWeight && this.bm25Col && !abstains(this.bm25Col, question)) {
        const bestS = new Map(), bestE = new Map();
        const colScores = this.bm25Col.scores(question);
        const colShares = this.lexicalConfidence !== "none" ? this.bm25Col.explained(question) : null;
        colScores.forEach((sv, j) => {
          const q = this.order[this.colOwner[j]];
          if (!allowedSet.has(q) || sv <= 0) return;
          if (sv > (bestS.get(q) || 0.0)) bestS.set(q, sv);
          if (colShares && colShares[j] > (bestE.get(q) || 0.0)) bestE.set(q, colShares[j]);
        });
        colRank = competitionRank([...bestS.entries()]);
        if (colShares) { let best = 0.0; for (const v of bestE.values()) best = Math.max(best, v); colConf = shareVote(this.lexicalConfidence, bestE, best); }
      }
      const qTokens = expandJoins(tokenize(question), vocab);
      const namedIn = (d) => { const nm = tokenize(d.name); if (!nm.length || nm.length > qTokens.length) return false; for (let i = 0; i + nm.length <= qTokens.length; i++) { let ok = true; for (let j = 0; j < nm.length; j++) if (qTokens[i + j] !== nm[j]) { ok = false; break; } if (ok) return true; } return false; };
      const namedToks = new Map();
      for (const q of allowed) if (namedIn(this.docs.get(q))) namedToks.set(q, tokenize(this.docs.get(q).name));
      const namedBest = new Set();
      for (const [q, toks] of namedToks) {
        let covered = false;
        for (const [q2, other] of namedToks)
          if (q2 !== q && other.length > toks.length && other.slice(0, toks.length).join(" ") === toks.join(" ")) covered = true;
        if (!covered) namedBest.add(q);
      }
      let fused = [];
      for (const q of allowed) {
        let s = 0.0;
        if (vecRank.has(q)) s += vw / (K + vecRank.get(q) + 1);
        if (lexRank.has(q)) s += lw * lexConf(q) / (K + lexRank.get(q) + 1);
        if (nameRank.has(q)) s += NAME_WEIGHT * nameConf(q) / (K + nameRank.get(q) + 1);
        if (proseRank.has(q)) s += PROSE_WEIGHT * proseConf(q) / (K + proseRank.get(q) + 1);
        if (colRank.has(q)) s += this.columnWeight * colConf(q) / (K + colRank.get(q) + 1);
        if (s && this.shadows.has(q)
            && (allowedSet.has(this.shadows.get(q)) || !this.docs.has(this.shadows.get(q)))
            && !namedIn(this.docs.get(q))) s *= SHADOW_PENALTY;

        if (s && namedBest.has(q)) s *= NAMED_BOOST;
        if (s) fused.push([q, s]);
      }
      // FIX B: a tie can survive fix A and arrive here with nothing
      // left to break it. Array.prototype.sort is stable, so it then
      // falls back on insertion order -- reflection order again.
      fused.sort((a, b) => (b[1] - a[1]) || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
      // The join graph votes last -- twin of Catalog._join_lift. The body
      // channel's slot below still reports the unlifted score, as catalog.py does.
      const unlifted = new Map(fused);
      fused = this._joinLift(fused, who);
      const chosen = [], taken = new Set();
      for (const name of pin) for (const [q, d] of this.docs) if ((q === name || d.name === name) && allowedSet.has(q) && !taken.has(q)) { chosen.push({ doc: d, score: 1.0, reason: "pinned" }); taken.add(q); }
      const keep = Math.max(0, topK - Math.floor(topK * RESERVED_SHARE + 1e-9)), protectedPicks = new Set();
      for (const [q, s] of fused) { if (chosen.length >= topK) break; if (!taken.has(q)) { const reason = vecRank.has(q) && lexRank.has(q) ? "hybrid" : vecRank.has(q) ? "vector" : "lexical"; chosen.push({ doc: this.docs.get(q), score: s, reason }); taken.add(q); if (protectedPicks.size < keep) protectedPicks.add(q); } }
      // Column evidence gets one slot -- twin of the block in catalog.py.
      // The body channel is the only one that sees columns, so its single
      // best hit is the one piece of evidence nothing else guarantees. Same
      // budget rules as coverage below: displaces the weakest ranked pick,
      // never a pinned or covering one, and is abandoned rather than break
      // the budget. A no-op wherever the best lexical match already made the
      // cut, which is every small schema.
      if (lexRank.size) {
        const fusedScore = unlifted;
        let bodyBest = null;
        for (const [q, r] of lexRank)
          if (bodyBest === null || r < lexRank.get(bodyBest) || (r === lexRank.get(bodyBest) && q < bodyBest)) bodyBest = q;
        if (bodyBest !== null && lexRank.get(bodyBest) === 0 && allowedSet.has(bodyBest) && !taken.has(bodyBest)) {
          if (chosen.length >= topK) {
            let dropped = false;
            for (let i = chosen.length - 1; i >= 0; i--)
              // qname(doc), not doc.qname: the JS doc objects carry no such
              // property, so the first version deleted `undefined`, left the
              // dropped table marked as taken, and FK expansion then skipped
              // it -- one table short of the Python result on 6 of 1,789
              // parity cases.
              if (chosen[i].reason !== "pinned" && chosen[i].reason !== "covers" && !protectedPicks.has(qname(chosen[i].doc))) { taken.delete(qname(chosen[i].doc)); chosen.splice(i, 1); dropped = true; break; }
            if (!dropped) bodyBest = null;
          }
          if (bodyBest !== null) { chosen.push({ doc: this.docs.get(bodyBest), score: fusedScore.get(bodyBest) || 0.0, reason: "covers" }); taken.add(bodyBest); }
        }
      }
      // Cover every thing the question named -- same rule as catalog.py, and
      // inside topK, never beyond it.
      if (this.bm25Name && this.bm25Name.idf.size) {
        const covered = new Set();
        for (const sc of chosen) for (const t of tokenize(nameText(sc.doc))) covered.add(t);
        const coveredStems = new Set([...covered].map(stemToken));
        const uncovered = [];
        for (const t of qTokens)
          if (t.length > 2 && !BOOST_STOP.has(t)
              && (this.bm25Name.idf.get(t) || 0) >= COVERAGE_MIN_IDF
              && !covered.has(t) && !coveredStems.has(stemToken(t))
              && !uncovered.includes(t)) uncovered.push(t);
        const dims = this.dimensions();
        for (const token of uncovered.slice(0, COVERAGE_MAX)) {
          // Among the objects carrying this word, prefer the one the schema
          // itself treats as the thing -- the one other objects point at.
          let best = null, fallback = null;
          for (const [q, sv] of fused) {
            if (taken.has(q)) continue;
            if (!tokenize(nameText(this.docs.get(q))).includes(token)) continue;
            if (fallback === null) fallback = [q, sv];   // `fused` is sorted
            if (dims.has(q)) { best = [q, sv]; break; }
          }
          best = best || fallback;
          if (!best) continue;
          if (chosen.length >= topK) {
            let dropped = false;
            for (let i2 = chosen.length - 1; i2 >= 0; i2--)
              if (chosen[i2].reason !== "pinned" && chosen[i2].reason !== "covers" && !protectedPicks.has(qname(chosen[i2].doc))) {
                // qname(doc), as above: `.doc.qname` is undefined on these objects.
                taken.delete(qname(chosen[i2].doc)); chosen.splice(i2, 1); dropped = true; break;
              }
            if (!dropped) break;
          }
          chosen.push({ doc: this.docs.get(best[0]), score: best[1], reason: "covers" });
          taken.add(best[0]);
        }
      }
      if (expandFks) {
        const reached = [];
        for (const sc of [...chosen]) for (const fk of (sc.doc.foreign_keys || [])) for (const q of allowed) { const d = this.docs.get(q); if (d.name.toLowerCase() === fk.ref_table.toLowerCase() && !taken.has(q)) { chosen.push({ doc: d, score: 0.0, reason: "fk" }); taken.add(q); reached.push(d); } }
        // One more hop, only from a reached table that names nothing, only to
        // one that holds a name -- twin of the name hop in catalog.py.
        for (const d0 of reached) {
          if (namesSomething(d0)) continue;
          for (const fk of (d0.foreign_keys || [])) for (const q of allowed) { const d = this.docs.get(q); if (d.name.toLowerCase() === fk.ref_table.toLowerCase() && !taken.has(q) && namesSomething(d)) { chosen.push({ doc: d, score: 0.0, reason: "fk" }); taken.add(q); } }
        }
      }
      return {
        question, hits: chosen, totalObjects: this.order.length,
        tableNames: chosen.map((h) => qname(h.doc)),
        promptFragment: (maxColumns = 40) => chosen.map((h) => renderDdl(h.doc, maxColumns)).join("\n\n"),
        explain: () => chosen.map((h) => `${h.score.toFixed(3).padStart(6)}  ${h.reason.padEnd(8)}  ${qname(h.doc)}`).join("\n"),
      };
    }
    fullSchema(maxColumns = 40) { return [...this.docs.values()].map((d) => renderDdl(d, maxColumns)).join("\n\n"); }
  }

  // ---------------- token estimate (tests/bench.py) ----------------
  // Python's round() is round-half-to-even; Math.round is half-up. Match Python.
  function roundHalfEven(x) { const f = Math.floor(x), d = x - f; if (d < 0.5) return f; if (d > 0.5) return f + 1; return f % 2 === 0 ? f : f + 1; }
  function estimateTokens(text) {
    let n = 0;
    for (const piece of (text.match(/[A-Za-z]+|[0-9]|[^\sA-Za-z0-9]/g) || [])) n += /^[A-Za-z]+$/.test(piece) ? Math.max(1, roundHalfEven(piece.length / 4)) : 1;
    return n;
  }

  return { Catalog, HashingEmbedder, BM25, tokenize, principal, renderDdl, embedText, estimateTokens, qname, cosineDistance };
});
