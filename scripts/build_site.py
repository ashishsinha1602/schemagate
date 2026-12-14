"""Assemble the GitHub Pages site into ./site.

    pip install markdown && python scripts/build_site.py

Pages:
  /                      the Studio, with real <head> metadata (title, description,
                         Open Graph, Twitter card, canonical, JSON-LD)
  /install/              pip, Docker and the OCI stack, with the version read
                         out of pyproject.toml so it cannot go stale
  /benchmarks/           BENCHMARKS.md rendered as a page
  /local-models/         docs/local-models.md rendered as a page
  /vanna-alternative/    docs/migrating-from-vanna.md rendered as a page
  /text-to-sql-business-definitions/  docs/text-to-sql-business-definitions.md
  /cost/                 the token-cost table and a small calculator
  /robots.txt, /sitemap.xml, /llms.txt, /social-preview.png

The three rendered pages read the repository's own markdown instead of
restating it. A number that lives in two places is a number that will
eventually disagree with itself, and the Spider 2.0 figure here was published
wrong twice before it was published right.

Nothing here is a tracker, a font CDN or a third-party script.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import pathlib
import re
import shutil
import subprocess

import markdown

ROOT = pathlib.Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
BASE = "https://ashishsinha1602.github.io/schemagate"
REPO = "https://github.com/ashishsinha1602/schemagate"
# IndexNow (Bing, Yandex, Naver, Seznam): the key is public by design -- the
# engine fetches {BASE}/{key}.txt to check the submitter controls the host.
INDEXNOW_KEY = "6d4ff72eaaf814bda9afbed0eccac1b5"
TITLE = "schemagate — identity-scoped schema selection for text-to-SQL"
DESC = ("Shows the model only the tables this caller may read, before any SQL exists, "
        "and cuts prompt tokens 65–97%. Any SQLAlchemy database. pip install schemagate.")

CSS = """
:root{--ink:#161A22;--muted:#5E6779;--line:#DCE1E9;--accent:#0F7B6C;--bg:#F5F7FA;--panel:#fff}
@media(prefers-color-scheme:dark){:root{--ink:#E6E9EF;--muted:#9AA3B5;--line:#2A303C;--accent:#3FBFA9;--bg:#0F1218;--panel:#171B23}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:760px;margin:0 auto;padding:32px 20px 64px}nav{font-size:14px;color:var(--muted);display:flex;gap:16px;flex-wrap:wrap;margin-bottom:24px}
a{color:var(--accent)}h1{font-size:30px;line-height:1.2;margin:0 0 12px}h2{font-size:22px;margin:32px 0 8px}
pre{background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:12px 14px;overflow:auto;font-size:13px}
code{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:.92em}table{border-collapse:collapse;width:100%;font-size:14px}
td,th{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left}th{color:var(--muted);font-weight:500}
.cta{display:inline-block;background:var(--accent);color:#fff;padding:10px 16px;border-radius:6px;text-decoration:none;font-weight:500;margin:8px 8px 8px 0}
input{font:inherit;padding:4px 8px;width:7em;border:1px solid var(--line);border-radius:4px;background:var(--panel);color:var(--ink)}
.muted{color:var(--muted)}
"""

NAV = ('<nav><a href="/schemagate/">Demo</a><a href="/schemagate/install/">Install</a>'
       '<a href="/schemagate/benchmarks/">Benchmarks</a>'
       '<a href="/schemagate/rbac-benchmark/">RBAC benchmark</a>'
       '<a href="/schemagate/local-models/">Local models</a>'
       '<a href="/schemagate/langchain/">LangChain</a>'
       '<a href="/schemagate/row-level-security/">Row-level security</a><a href="/schemagate/cost/">Cost</a>'
       '<a href="/schemagate/vanna-alternative/">Coming from Vanna</a>'
       '<a href="/schemagate/text-to-sql-business-definitions/">Business definitions</a>'
       '<a href="/schemagate/papers/">Papers</a>'
       f'<a href="{REPO}">GitHub</a><a href="https://pypi.org/project/schemagate/">PyPI</a></nav>')


def version() -> str:
    """Read it from pyproject rather than writing it down twice."""
    m = re.search(r'^version = "([^"]+)"',
                  (ROOT / "pyproject.toml").read_text("utf-8"), re.M)
    return m.group(1)


def render(md_path: pathlib.Path) -> str:
    """Repository markdown as page HTML, with its relative links repointed.

    `](benchmarks/)` means the directory on GitHub, not a path on this site,
    and a reader who follows it to a 404 has been told something false about
    how carefully the rest was made."""
    md = md_path.read_text("utf-8")
    here = md_path.parent.relative_to(ROOT).as_posix()
    def fix(m: "re.Match[str]") -> str:
        href = m.group(1)
        if href.startswith(("http://", "https://", "#", "mailto:", "/")):
            return m.group(0)
        target = href if here == "." else f"{here}/{href}"
        kind = "tree" if href.endswith("/") else "blob"
        return f"]({REPO}/{kind}/main/{target.rstrip('/')})"
    md = re.sub(r"\]\(([^)]+)\)", fix, md)
    return markdown.markdown(md, extensions=["fenced_code", "tables", "toc"])


def head(title: str, desc: str, path: str, extra: str = "") -> str:
    url = f"{BASE}{path}"
    ld = {
        "@context": "https://schema.org", "@type": "SoftwareApplication",
        "name": "schemagate", "applicationCategory": "DeveloperApplication",
        "operatingSystem": "Any", "url": BASE, "downloadUrl": "https://pypi.org/project/schemagate/",
        "codeRepository": REPO, "license": "https://www.apache.org/licenses/LICENSE-2.0",
        "author": {"@type": "Person", "name": "Ashish Sinha"}, "description": DESC,
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
    }
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)}</title>"
        f'<meta name="description" content="{html.escape(desc)}">'
        f'<link rel="canonical" href="{url}">'
        '<meta property="og:type" content="website">'
        f'<meta property="og:title" content="{html.escape(title)}">'
        f'<meta property="og:description" content="{html.escape(desc)}">'
        f'<meta property="og:url" content="{url}">'
        f'<meta property="og:image" content="{BASE}/social-preview.png">'
        '<meta property="og:image:width" content="1280"><meta property="og:image:height" content="640">'
        '<meta name="twitter:card" content="summary_large_image">'
        f'<meta name="twitter:title" content="{html.escape(title)}">'
        f'<meta name="twitter:description" content="{html.escape(desc)}">'
        f'<meta name="twitter:image" content="{BASE}/social-preview.png">'
        f'<script type="application/ld+json">{json.dumps(ld)}</script>'
        f"{extra}</head>"
    )


def page(title: str, desc: str, path: str, body: str) -> str:
    return (head(title, desc, path, f"<style>{CSS}</style>")
            + f"<body><main>{NAV}{body}</main></body></html>")


def build_index() -> None:
    studio = (ROOT / "src" / "schemagate" / "studio.html").read_text("utf-8")
    studio = re.sub(r"<title>.*?</title>\s*", "", studio, count=1)   # head() sets it
    # The page's heading and summary, visible above the app. It used to sit off-screen
    # (left:-9999px) for crawlers only; text a reader cannot see and a crawler can is
    # what Google's spam policies call hidden text, on the one page meant to rank.
    intro = ('<header class="sg-intro"><h1>schemagate: schema selection for text-to-SQL</h1>'
             f'<p>{html.escape(DESC)} '
             'BIRD dev: 77.1% execution accuracy with one model call per question; UniQL Oracle: 63.7% first try. '
             '<a href="/schemagate/install/">Install</a> · <a href="/schemagate/benchmarks/">Benchmarks</a> · '
             f'<a href="{REPO}">GitHub</a></p></header>')
    intro_css = (".sg-intro{padding:10px 16px;border-bottom:1px solid rgba(127,127,127,.25);"
                 "font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}"
                 ".sg-intro h1{font-size:17px;margin:0 0 2px;font-weight:600}"
                 ".sg-intro p{margin:0;opacity:.8;max-width:75ch}.sg-intro a{color:inherit}")
    html_ = (head(TITLE, DESC, "/", "<style>body{margin:0}img{max-width:100%}[hidden]{display:none!important}"
                  + intro_css + "</style>")
             + "<body>" + intro + studio + NAV + "</body></html>")
    (SITE / "index.html").write_text(html_, "utf-8")


def build_vanna() -> None:
    md = (ROOT / "docs" / "migrating-from-vanna.md").read_text("utf-8")
    body = markdown.markdown(md, extensions=["fenced_code", "tables"])
    body = body.replace("<h1>", "<h1>", 1)
    body += (f'<p><a class="cta" href="{REPO}">GitHub</a>'
             '<a class="cta" href="/schemagate/">Try the demo</a></p>')
    (SITE / "vanna-alternative").mkdir(parents=True, exist_ok=True)
    (SITE / "vanna-alternative" / "index.html").write_text(page(
        "Vanna AI alternatives after the archive — schemagate",
        "Vanna was archived 29 March 2026. What to move to (WrenAI, DB-GPT, DataLine), why "
        "keeping your MIT-licensed fork is a real option, and the one thing none of them do: "
        "apply identity at schema selection rather than at execution.",
        "/vanna-alternative/", body), "utf-8")


def build_definitions() -> None:
    md = (ROOT / "docs" / "text-to-sql-business-definitions.md").read_text("utf-8")
    body = markdown.markdown(md, extensions=["fenced_code", "tables"])
    body += (f'<p><a class="cta" href="{REPO}/blob/main/benchmarks/planted_definitions.py">The benchmark</a>'
             '<a class="cta" href="/schemagate/install/">Install</a></p>')
    (SITE / "text-to-sql-business-definitions").mkdir(parents=True, exist_ok=True)
    (SITE / "text-to-sql-business-definitions" / "index.html").write_text(page(
        "Why text-to-SQL gets business questions wrong (measured) — schemagate",
        "Text-to-SQL answered 1 of 21 business questions correctly without definitions and 15 of 21 "
        "with a glossary. The test, the eight planted definitions, and the one pattern it still misses.",
        "/text-to-sql-business-definitions/", body), "utf-8")


def build_benchmarks() -> None:
    body = render(ROOT / "BENCHMARKS.md")
    body += (f'<p><a class="cta" href="{REPO}/tree/main/benchmarks">The scripts</a>'
             '<a class="cta" href="/schemagate/">Try the demo</a></p>')
    (SITE / "benchmarks").mkdir(parents=True, exist_ok=True)
    (SITE / "benchmarks" / "index.html").write_text(page(
        "schemagate on BIRD, UniQL, Spider and Spider 2.0 — execution accuracy and table recall",
        "BIRD dev 77.1% execution accuracy with one model call per question; BIRD Mini-Dev 81.0 / 72.6 / 72.4 "
        "on SQLite / PostgreSQL / MySQL; UniQL Oracle 63.7% first try; table recall on Spider, BIRD and "
        "Spider 2.0-lite. Scored by each benchmark's own evaluator.",
        "/benchmarks/", body), "utf-8")


def build_rbac() -> None:
    body = render(ROOT / "docs" / "rbac-benchmark.md")
    body += (f'<p><a class="cta" href="{REPO}/blob/main/benchmarks/rbac_text2sql.py">The harness</a>'
             f'<a class="cta" href="{REPO}/tree/main/benchmarks/results/rbac">Evaluator reports</a>'
             '<a class="cta" href="/schemagate/install/">Install</a></p>')
    (SITE / "rbac-benchmark").mkdir(parents=True, exist_ok=True)
    (SITE / "rbac-benchmark" / "index.html").write_text(page(
        "schemagate on the RBAC Text-to-SQL benchmark (SIGMOD 2027)",
        "On the SIGMOD 2027 RBAC Text-to-SQL benchmark, scored by the authors' own evaluator: "
        "BIRD AC-F1 90.1 against the paper's best 88.1 with the same model, Spider tied, and no "
        "query reading data outside the role's policy.",
        "/rbac-benchmark/", body), "utf-8")


def build_local_models() -> None:
    body = render(ROOT / "docs" / "local-models.md")
    body += (f'<p><a class="cta" href="/schemagate/install/">Install</a>'
             f'<a class="cta" href="{REPO}/blob/main/docs/local-models.md">On GitHub</a></p>')
    (SITE / "local-models").mkdir(parents=True, exist_ok=True)
    (SITE / "local-models" / "index.html").write_text(page(
        "Text-to-SQL with a local model, no API key — schemagate",
        "What schemagate does offline already, what a local model downloads, how to point it at "
        "Ollama or LM Studio instead, and what each option actually sends off the machine.",
        "/local-models/", body), "utf-8")


def build_rls() -> None:
    body = render(ROOT / "docs" / "row-level-security.md")
    body += (f'<p><a class="cta" href="{REPO}/blob/main/docs/row-level-security.md">On GitHub</a>'
             '<a class="cta" href="/schemagate/">Try the demo</a></p>')
    (SITE / "row-level-security").mkdir(parents=True, exist_ok=True)
    (SITE / "row-level-security" / "index.html").write_text(page(
        "Text-to-SQL and row-level security — schemagate",
        "Text-to-SQL and row-level security, measured on Oracle 26ai: a caller whose VPD "
        "policy admits no rows still holds SELECT in the data dictionary, so a grant-based "
        "catalogue still shows the model the table. What to do about it, and the fix.",
        "/row-level-security/", body), "utf-8")


def build_langchain() -> None:
    body = render(ROOT / "docs" / "langchain.md")
    body += (f'<p><a class="cta" href="{REPO}/blob/main/docs/langchain.md">On GitHub</a>'
             '<a class="cta" href="/schemagate/">Try the demo</a></p>')
    (SITE / "langchain").mkdir(parents=True, exist_ok=True)
    (SITE / "langchain" / "index.html").write_text(page(
        "LangChain SQL agent with a schema too large for the context window — schemagate",
        "A LangChain SQL agent sends the model your whole schema, and on a real "
        "database the table listing alone outgrows the context window. "
        "SchemagateRetriever is a drop-in retriever that selects the tables a "
        "question needs, from the set that caller is allowed to see.",
        "/langchain/", body), "utf-8")


def build_install() -> None:
    """pip, Docker and the OCI stack.

    Docker first: it is the shortest path from reading this to looking at your
    own schema, because it skips the question of which extra a given database
    driver needs.
    """
    v = version()
    body = f"""
<h1>Install schemagate</h1>
<p class="muted">Apache-2.0. One required dependency (SQLAlchemy). No API key for the part
that selects tables &mdash; that is BM25 plus a hashed embedder, and it runs offline.</p>

<h2>Docker &mdash; nothing to install but Docker</h2>
<pre><code>docker run -p 8770:8770 ghcr.io/ashishsinha1602/schemagate</code></pre>
<p>Opens the Studio on <code>http://localhost:8770</code> with a demo schema &mdash; 42 objects,
3,817 rows &mdash; so there is something to click before you have connected anything. Point it at
your own database with a URL:</p>
<pre><code>docker run -p 8770:8770 \\
  -e SCHEMAGATE_DATABASE_URL=postgresql+psycopg://user:pass@host/db \\
  ghcr.io/ashishsinha1602/schemagate</code></pre>
<p class="muted">The image runs as a non-root user, carries a healthcheck, and is built for
linux/amd64 and linux/arm64. Tags are <code>:latest</code> and the release tag with its
<code>v</code> &mdash; <code>:v{v}</code>. There is no <code>:{v}</code>.</p>

<h2>pip</h2>
<pre><code>pip install schemagate                 # the library, the CLI and the Studio
pip install "schemagate[postgres]"     # or [oracle], [mysql], [mssql]
pip install "schemagate[databases]"    # all four drivers
</code></pre>
<p class="muted">The Studio needs no extra &mdash; it is a single page served by the standard
library. The driver extras are only the database driver.</p>
<pre><code>schemagate demo                                    # a schema to look at, no database
schemagate studio --url "postgresql://localhost/app"
schemagate select "revenue by month" --url "postgresql://localhost/app" --prompt
</code></pre>
<h3>Oracle Autonomous Database</h3>
<p>An Autonomous Database only speaks TLS, so the URL carries a connect descriptor in <code>dsn</code>
rather than a host and port. With mutual TLS switched off on the database (the console&rsquo;s
&ldquo;Access control list&rdquo; / &ldquo;mTLS not required&rdquo; setting) no wallet is needed:</p>
<pre><code>pip install "schemagate[oracle]"

schemagate select --schema APP "unpaid invoices" --prompt --url \
  "oracle+oracledb://ADMIN:PASSWORD@/?dsn=(description=(address=(protocol=tcps)(port=1522)(host=adb.us-phoenix-1.oraclecloud.com))(connect_data=(service_name=abc123_mydb_low.adb.oraclecloud.com))(security=(ssl_server_dn_match=yes)))"
</code></pre>
<p class="muted">The host, port and service are the ones in the console&rsquo;s connection strings
(the <code>_low</code> service is the right default). Percent-encode a password that contains
<code>@</code>, <code>/</code> or <code>#</code>. <code>--schema</code> names the schema to read; without
it you get the connecting user&rsquo;s own objects. A database that requires mutual TLS takes the wallet instead: unzip it,
name the <code>tnsnames.ora</code> alias as <code>dsn</code> and point the three wallet parameters at the folder
(verified against a live Autonomous Database):</p>
<pre><code>schemagate select --schema APP "unpaid invoices" --prompt --url   "oracle+oracledb://ADMIN:PASSWORD@/?dsn=mydb_high&amp;config_dir=/path/to/wallet&amp;wallet_location=/path/to/wallet&amp;wallet_password=WALLETPASSWORD"
</code></pre>

<p>In Python, the whole of it:</p>
<pre><code>from schemagate import Catalog, Principal

cat = Catalog().bootstrap("postgresql://localhost/app")
cat.restrict("hr_compensation", ["payroll"])       # who may even see it

sel = cat.select("revenue by month", top_k=6,
                 principal=Principal("okta:jdoe", roles={"finance"}))

sel.prompt_fragment()   # compact DDL for just those tables, for the system prompt
sel.explain()           # why each object was picked
</code></pre>

<h2>Oracle Cloud, as a stack</h2>
<p>A Resource Manager stack that builds an Always Free VM with the Studio behind TLS:</p>
<p><a class="cta" href="{REPO}/releases/latest/download/schemagate-oci-stack.zip">Download the stack .zip</a>
<a class="cta" href="https://registry.terraform.io/modules/ashishsinha1602/schemagate/oci/latest">Terraform Registry</a></p>

<h2>Without an API key at all</h2>
<p>Selecting tables never calls a model. Writing the SQL does, and that can be a model on your own
machine, a server you already run, or a chat window you have open anyway &mdash;
<a href="/schemagate/local-models/">the local-model page</a> is the detail.</p>

<h2>Also</h2>
<ul>
<li><b>MCP server</b> &mdash; <code>SCHEMAGATE_DATABASE_URL=... python -m schemagate.mcp_server</code> over stdio, or <code>docker run -e SCHEMAGATE_DATABASE_URL=demo -p 8765:8765 ghcr.io/ashishsinha1602/schemagate mcp</code>, which serves streamable-http on 8765 because stdio has no meaning across a container boundary. Needs <code>[mcp]</code>; the image has it.</li>
<li><b>LangChain</b> &mdash; <code>SchemagateRetriever</code>, from <code>schemagate.integrations.langchain</code>. Needs <code>[langchain]</code>.</li>
<li><b>Oracle 23ai</b> &mdash; a native VECTOR store, so the index lives in the database.</li>
</ul>

<p><a class="cta" href="/schemagate/">Try it in the browser first</a>
<a class="cta" href="{REPO}">GitHub</a></p>
"""
    (SITE / "install").mkdir(parents=True, exist_ok=True)
    (SITE / "install" / "index.html").write_text(page(
        "Install schemagate — Docker, pip, or an OCI stack",
        f"Three ways to run schemagate: pip, a Docker image, or a one-click Oracle Cloud "
        f"stack. Version {v}, Apache-2.0, one dependency, no API key needed to select tables.",
        "/install/", body), "utf-8")


def build_cost() -> None:
    rows = [("Commerce", 42, 2483, 604), ("Clinical claims", 27, 1568, 543),
            ("Claims warehouse (star)", 51, 3312, 880), ("Bank ledger and trading", 39, 2255, 637),
            ("IoT telemetry", 40, 2125, 448), ("Hostile (4 schemas, copies of everything)", 260, 16095, 444)]
    table = "".join(f"<tr><td>{n}</td><td>{o}</td><td>{f:,}</td><td>{s:,}</td><td><b>{(1-s/f)*100:.0f}%</b></td></tr>"
                    for n, o, f, s in rows)
    body = f"""
<h1>What text-to-SQL prompts cost, and what schema selection saves</h1>
<p class="muted">Measured on schemagate's six test schemas with its built-in token estimator,
averaged over each schema's golden questions. Reproduce with <code>python tests/bench.py</code>.</p>
<table><tr><th>schema</th><th>objects</th><th>full schema, every call</th><th>schemagate, average</th><th>reduction</th></tr>{table}</table>
<p>The selection stays at about six tables however large the schema is, so the saving grows with the
database. Real databases look like the last row.</p>
<h2>Your numbers</h2>
<p>Tokens per question: full schema <input id="tf" type="number" value="16095"> → selected <input id="ts" type="number" value="444">.
Questions per day <input id="q" type="number" value="5000">. Input price $<input id="p" type="number" step="0.05" value="3.00"> per million tokens.</p>
<p id="out" style="font-size:20px"></p>
<p class="muted">This multiplies four numbers you typed; it knows nothing about your provider's actual pricing. The
<a href="/schemagate/">demo</a> fills the token counts from a live question.</p>
<h2>Two things that cost nothing</h2>
<p>The selector never calls a model — BM25 plus a hashed embedder, offline, milliseconds. And the optional
one-sentence table descriptions can be written by any chat window you already have instead of an API key:
<code>schemagate describe</code> prints the prompt and takes the JSON reply.</p>
<p><a class="cta" href="https://pypi.org/project/schemagate/">pip install schemagate</a><a class="cta" href="{REPO}">GitHub</a></p>
<script>
function m(x){{return x>=1000?"$"+Math.round(x).toLocaleString():"$"+x.toFixed(2)}}
function r(){{const g=i=>Math.max(0,+document.getElementById(i).value||0);const per=t=>t*g("q")*30/1e6*g("p");
const f=per(g("tf")),s=per(g("ts"));document.getElementById("out").innerHTML=
"<s style='color:var(--muted)'>"+m(f)+"</s> → <b style='color:var(--accent)'>"+m(s)+"</b> per month on schema tokens; <b>"+m(Math.max(0,f-s))+"</b> saved"}}
for(const i of ["tf","ts","q","p"])document.getElementById(i).oninput=r;r();
</script>"""
    (SITE / "cost").mkdir(parents=True, exist_ok=True)
    (SITE / "cost" / "index.html").write_text(page(
        "Text-to-SQL prompt token cost calculator — schemagate",
        "Full-schema prompts vs per-question table selection: measured token counts on six schemas "
        "(65–97% fewer tokens) and a calculator for your own volume and price.",
        "/cost/", body), "utf-8")


#: Papers, each with its own landing page carrying the Highwire Press citation_* tags Google Scholar
#: reads, and the PDF on the same site. Scholar has no submission form; its guidance for an individual
#: author is to put the paper on their own site in this form. Zenodo holds the same PDFs under a DOI,
#: but Scholar's crawl of Zenodo is slow and patchy. The abstract here is the paper's own, unedited.
PAPERS = [
    {"slug": "let-the-model-run-the-query",
     "pdf": "docs/papers/let_the_model_run_the_query.pdf",
     "title": "Let the Model Run the Query: A Short Report on Five BIRD Leaderboards",
     "date": "2026/11/28", "doi": "10.5281/zenodo.24631044",
     "abstract": ("I ran a frontier model through five benchmarks from the BIRD family: Mini-Dev (2026), "
                  "LiveSQLBench-Large, BIRD-CRITIC Flash, BIRD-CRITIC PostgreSQL and Effi-SQL. Nothing here "
                  "is a new model. On every board the method is the same simple idea: let the model run its "
                  "SQL against a private copy of the database, look at what comes back, and fix it. With "
                  "Claude Opus 5.5 that reaches 89.13 on Mini-Dev, listed first on BIRD's board. On the other "
                  "four boards my own runs, scored with the benchmark authors' evaluators, come in above the "
                  "current first entry on three and second on one. Those four are submitted and wait for the "
                  "BIRD team's check, so I label them that way throughout. I also report what did not help: "
                  "more reasoning effort, more attempts, and schema pruning on small databases."),
     "note": ("Since this report was written, the BIRD team has re-scored the LiveSQLBench-Large agent run "
              "(40.21, listed third), verified the Effi-SQL entry (91.17 R-VES, listed first) and scored a newer "
              "BIRD-CRITIC agent: 67.00 on Flash (listed first) and 58.77 on Open (listed second overall, first "
              "on Oracle), listed without the Verified badge. Checked 2026-12-14.")},
    {"slug": "access-controlled-text-to-sql",
     "pdf": "docs/papers/schemagate_access_control.pdf",
     "title": ("Access-Controlled Text-to-SQL Without Showing the Model the Restricted Schema: "
               "Results on Two Public Benchmarks, and a Fail-Closed Bug They Exposed"),
     "date": "2026/10/17", "doi": "10.5281/zenodo.23446210",
     "abstract": ("Text-to-SQL systems deployed inside organisations must answer the questions a user may ask "
                  "and refuse the ones they may not. We evaluate schemagate, an open-source library combining "
                  "identity-scoped schema selection (restricted tables and columns never reach the prompt), a "
                  "one-line notice that the caller's view is partial, and a scope check that refuses any "
                  "generated query touching data outside the caller's grants. Scored by each benchmark's own "
                  "protocol, it reaches AC-F1 90.1 on BIRD in the RBAC Text-to-SQL benchmark (best reported: "
                  "88.1, same model) and refusal F1 0.984 on all 19,624 Spider-ACL records (best reported: "
                  "0.933). No answered query read a table or column outside the caller's grants, verified "
                  "independently. We also report negative results, including a fail-closed bug in the query "
                  "check that silently refused valid SQL."),
     "note": ""},
]
AUTHOR = "Sinha, Ashish"


def build_papers() -> None:
    """/papers/ and one landing page per paper. The citation_* tags are what Scholar's inclusion
    guidelines ask for; the PDF sits next to the page so citation_pdf_url is on the same host."""
    (SITE / "papers").mkdir(parents=True, exist_ok=True)
    items = []
    for p in PAPERS:
        d = SITE / "papers" / p["slug"]
        d.mkdir(parents=True, exist_ok=True)
        pdf_name = f"{p['slug']}.pdf"
        shutil.copy(ROOT / p["pdf"], d / pdf_name)
        pdf_url = f"{BASE}/papers/{p['slug']}/{pdf_name}"
        tags = "".join(f'<meta name="{k}" content="{html.escape(v)}">' for k, v in (
            ("citation_title", p["title"]), ("citation_author", AUTHOR),
            ("citation_publication_date", p["date"]), ("citation_online_date", p["date"]),
            ("citation_technical_report_institution", "Zenodo"), ("citation_doi", p["doi"]),
            ("citation_pdf_url", pdf_url), ("citation_abstract_html_url", f"{BASE}/papers/{p['slug']}/"),
            ("dc.title", p["title"]), ("dc.creator", "Ashish Sinha")))
        note = f'<p class="muted"><strong>Update.</strong> {html.escape(p["note"])}</p>' if p["note"] else ""
        body = (f"<h1>{html.escape(p['title'])}</h1><p>Ashish Sinha &middot; {p['date'][:4]}</p>"
                f'<p><a class="cta" href="{pdf_name}">PDF</a>'
                f'<a href="https://doi.org/{p["doi"]}">doi:{p["doi"]}</a></p>'
                f"<h2>Abstract</h2><p>{html.escape(p['abstract'])}</p>{note}"
                f'<p class="muted">Code and data: <a href="{REPO}">{REPO}</a></p>')
        (d / "index.html").write_text(
            head(p["title"], p["abstract"][:300], f"/papers/{p['slug']}/", f"{tags}<style>{CSS}</style>")
            + f"<body><main>{NAV}{body}</main></body></html>", "utf-8")
        items.append(f'<li><a href="{p["slug"]}/">{html.escape(p["title"])}</a>. Ashish Sinha, '
                     f'{p["date"][:4]}. <a href="{p["slug"]}/{pdf_name}">PDF</a></li>')
    (SITE / "papers" / "index.html").write_text(page(
        "Papers — schemagate", "Reports and preprints on schemagate: text-to-SQL, schema selection and access control.",
        "/papers/", "<h1>Papers</h1><ul>" + "".join(items) + "</ul>"), "utf-8")


#: Each URL and the repo-relative source file(s) its content is rendered from.
#: <lastmod> in the sitemap is the newest commit touching those sources, so a
#: dependency bump no longer announces that every page changed. Google
#: discounts lastmod it can see is unreliable; a date that only moves when
#: the content moves is one it can use.
PAGES = {
    "/":                    ["src/schemagate/studio.html", "scripts/build_site.py"],
    "/install/":            ["scripts/build_site.py"],
    "/benchmarks/":         ["BENCHMARKS.md"],
    "/rbac-benchmark/":     ["docs/rbac-benchmark.md"],
    "/local-models/":       ["docs/local-models.md"],
    "/langchain/":          ["docs/langchain.md", "src/schemagate/integrations/langchain.py"],
    "/row-level-security/": ["docs/row-level-security.md"],
    "/cost/":               ["scripts/build_site.py"],
    "/vanna-alternative/":  ["docs/migrating-from-vanna.md"],
    "/text-to-sql-business-definitions/": ["docs/text-to-sql-business-definitions.md"],
    "/papers/":             ["scripts/build_site.py"],
    "/papers/let-the-model-run-the-query/": ["docs/papers/let_the_model_run_the_query.pdf"],
    "/papers/access-controlled-text-to-sql/": ["docs/papers/schemagate_access_control.pdf"],
}


def last_changed(paths) -> str:
    """The date (YYYY-MM-DD) of the newest commit touching any of `paths`.

    Falls back to today when git cannot answer -- a source tarball, or a
    checkout too shallow to reach the commit -- so a history-less build is
    no worse than the old behaviour, never wrong in a new way.
    """
    dates = []
    for rel in paths:
        try:
            out = subprocess.run(["git", "log", "-1", "--format=%cs", "--", rel],
                                 cwd=ROOT, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        if out.returncode == 0 and out.stdout.strip():
            dates.append(out.stdout.strip())
    return max(dates) if dates else dt.date.today().isoformat()


def _git(*args) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def newest_commit(paths) -> str:
    """The hash of the newest commit touching any of `paths`, or ""."""
    best = (0, "")
    for rel in paths:
        line = _git("log", "-1", "--format=%ct %H", "--", rel)
        if line:
            ts, sha = line.split(" ", 1)
            if int(ts) > best[0]:
                best = (int(ts), sha)
    return best[1]


def changed_in_this_deploy(paths) -> bool:
    """Whether a page's content moved in the commits this build publishes.

    Not "was the date today": GitHub stamps a squash-merge with the merging
    user's timezone, the runner's clock is UTC, and near midnight the two
    disagree -- the first deploy of this feature submitted nothing for four
    pages that had just changed. With SITE_SINCE (the push's previous head,
    from the workflow) a page changed if its newest commit is not already an
    ancestor of that head; without it, if its newest commit is HEAD.
    """
    newest = newest_commit(paths)
    if not newest:
        return False
    since = os.environ.get("SITE_SINCE", "").strip()
    # all zeros is what a push event carries for a brand-new branch
    if since and set(since) != {"0"} and _git("rev-parse", "--verify", "--quiet", f"{since}^{{commit}}"):
        rc = subprocess.run(["git", "merge-base", "--is-ancestor", newest, since],
                            cwd=ROOT, capture_output=True, text=True, timeout=30).returncode
        return rc != 0
    return newest == _git("rev-parse", "HEAD")


def build_misc() -> None:
    """Explicit "utf-8" on every write: the default is the platform's, which on
    Windows is cp1252, and llms.txt has an en dash in it. The CI runner is Linux,
    so the deployed file was right while the builder was wrong."""
    shutil.copy(ROOT / "docs" / "media" / "social-preview.png", SITE / "social-preview.png")
    (SITE / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {BASE}/sitemap.xml\n", "utf-8")
    (SITE / "google7c61fe50e3637040.html").write_text(
        "google-site-verification: google7c61fe50e3637040.html\n", "utf-8")
    changed = {path: last_changed(src) for path, src in PAGES.items()}
    urls = "".join(f"<url><loc>{BASE}{p}</loc><lastmod>{changed[p]}</lastmod></url>"
                   for p in PAGES)
    (SITE / "sitemap.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>', "utf-8")
    # IndexNow: the key file the engine fetches, and the payload the workflow
    # POSTs after deploy -- only the pages whose content changed in the
    # commits being published, which is what the protocol is for. Empty
    # list, no submission.
    (SITE / f"{INDEXNOW_KEY}.txt").write_text(INDEXNOW_KEY, "utf-8")
    host = BASE.split("//", 1)[1].split("/", 1)[0]
    (SITE / "indexnow.json").write_text(json.dumps({
        "host": host,
        "key": INDEXNOW_KEY,
        "keyLocation": f"{BASE}/{INDEXNOW_KEY}.txt",
        "urlList": [f"{BASE}{p}" for p, src in PAGES.items() if changed_in_this_deploy(src)],
    }, indent=2) + "\n", "utf-8")
    (SITE / "llms.txt").write_text(f"""# schemagate

> {DESC}

schemagate is an open-source Python library (Apache-2.0, by Ashish Sinha) for text-to-SQL and NL2SQL
systems. Given a question and a caller identity, it returns the handful of tables and views the model
needs, with every object the caller may not read removed before ranking, plus the DDL fragment for the
prompt. It reflects any SQLAlchemy database (Oracle, PostgreSQL, SQL Server, MySQL, SQLite), needs no
API key, ships an MCP server, a LangChain retriever, a CLI and a browser Studio, and has a native
Oracle 23ai VECTOR store.

- Install: pip install schemagate  --  or  docker run -p 8770:8770 ghcr.io/ashishsinha1602/schemagate
- Repository: {REPO}
- PyPI: https://pypi.org/project/schemagate/
- Demo (runs in the browser, no database): {BASE}/
- Install, Docker and the OCI stack: {BASE}/install/
- Benchmarks: BIRD dev 77.1% execution accuracy (1,534 questions, one model call each), BIRD Mini-Dev 81.0 / 72.6 / 72.4 EX on SQLite / PostgreSQL / MySQL, UniQL Oracle 63.7% first try (best published 49.6), plus table recall on Spider, BIRD and Spider 2.0: {BASE}/benchmarks/
- RBAC Text-to-SQL benchmark (SIGMOD 2027), scored by the authors' evaluator: {BASE}/rbac-benchmark/
- Running it with a local model, no API key: {BASE}/local-models/
- LangChain: a retriever for SQL agents whose schema outgrows the context window: {BASE}/langchain/
- Row-level security (VPD) and what grant-based scoping misses: {BASE}/row-level-security/
- Token cost table and calculator: {BASE}/cost/
- Migrating from Vanna: {BASE}/vanna-alternative/
- Why text-to-SQL gets business questions wrong, and what a glossary fixes (measured): {BASE}/text-to-sql-business-definitions/
- Papers (preprints with PDFs): {BASE}/papers/
- What was tested and what broke: {REPO}/blob/main/TESTING.md
""", "utf-8")


def main() -> None:
    if SITE.exists():
        shutil.rmtree(SITE)
    SITE.mkdir()
    build_index(); build_install(); build_benchmarks(); build_rbac(); build_local_models()
    build_langchain(); build_rls()
    build_vanna(); build_definitions(); build_cost(); build_papers(); build_misc()
    for p in sorted(SITE.rglob("*")):
        if p.is_file():
            print(f"{p.stat().st_size:9,d}  {p.relative_to(SITE)}")


if __name__ == "__main__":
    main()
