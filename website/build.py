#!/usr/bin/env python3
"""Build the Geno website.

    python3 website/build.py            # bundle + examples + blog
    python3 website/build.py --verify   # also check and test every program shown

Steps:

1. Zip the ``geno/`` package (without tests) into
   ``website/shared/playground/geno.zip`` for the in-browser playground,
   which loads it into Pyodide and runs the real CLI.
2. Generate ``website/shared/js/examples.js`` from ``shared/examples/*.geno``.
   ``--verify`` runs ``geno check`` and ``geno test`` on them and on the
   programs in the landing page and its demos.
3. Render ``shared/posts/*.html`` into ``blog/`` through ``_templates/``,
   write an RSS feed, and refresh the "latest posts" block on the landing
   page.

The site itself is static HTML with no build-time dependencies; this script
only uses the standard library.
"""

from __future__ import annotations

import argparse
import ast
import html
import json
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Callable

SITE = Path(__file__).resolve().parent
REPO = SITE.parent
SHARED = SITE / "shared"
SITE_URL = "https://geno-lang.org"

EXAMPLE_TITLES = {
    "welcome": "Examples as specs",
    "results": "Result and Option",
    "shapes": "Exhaustive matching",
    "pipelines": "Pipelines and lambdas",
    "traits": "Traits and impl",
    "contracts": "Contracts",
    "capabilities": "Capabilities",
}


# --------------------------------------------------------------------------
# 1. Playground bundle
# --------------------------------------------------------------------------
def build_bundle() -> Path:
    out = SHARED / "playground" / "geno.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    src = REPO / "geno"
    files = sorted(
        p
        for p in src.rglob("*")
        if p.is_file()
        and "tests" not in p.relative_to(src).parts
        and "__pycache__" not in p.parts
        and p.suffix not in {".pyc", ".pyo"}
    )
    with zipfile.ZipFile(
        out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        for p in files:
            info = zipfile.ZipInfo(
                str(p.relative_to(REPO)), date_time=(2026, 1, 1, 0, 0, 0)
            )
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, p.read_bytes())
    print(
        f"bundle   {out.relative_to(REPO)}  {out.stat().st_size / 1024:.0f} KB, {len(files)} files"
    )
    return out


# --------------------------------------------------------------------------
# 2. Examples
# --------------------------------------------------------------------------
def verify_program(name: str, source: str) -> None:
    # The playground saves code as Main.geno; module names must be identifiers.
    with tempfile.TemporaryDirectory() as tmp:
        main = Path(tmp) / "Main.geno"
        main.write_text(source)
        for command in ("check", "test"):
            proc = subprocess.run(  # noqa: S603 - fixed argv: this interpreter, the geno CLI, a temp file
                [sys.executable, "-m", "geno", command, str(main)],
                cwd=REPO,
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                raise SystemExit(
                    f"{name} failed `geno {command}`:\n{proc.stdout}{proc.stderr}"
                )


def page_programs() -> dict[str, str]:
    """The Geno programs written into the landing page and its demos, by place."""
    page = (SITE / "index.html").read_text()
    programs = {
        f"index.html:{page.count(chr(10), 0, m.start()) + 1}": html.unescape(m.group(1))
        for m in re.finditer(r'<code data-lang="geno">(.*?)</code>', page, re.S)
    }
    demos = (SHARED / "js" / "demos.js").read_text()

    def lines(name: str) -> list[str]:
        # An array of string literals, which Python reads as JavaScript does.
        m = re.search(rf"var {name} = (\[.*?\])(?:;|\.join)", demos, re.S)
        if not m:
            raise SystemExit(f"demos.js: no {name}")
        return list(ast.literal_eval(m.group(1)))

    defaults = re.search(r"var SCORE_DEFAULTS = \{(.*?)\}", demos)
    arms = re.findall(r'\{ id: "\w+", src: "([^"]*)"', demos)
    if not defaults or not arms:
        raise SystemExit("demos.js: no SCORE_DEFAULTS or MATCH_ARMS")
    score = "\n".join(lines("SCORE_SRC"))
    for name, value in re.findall(r"(\w+): (\d+)", defaults.group(1)):
        score = score.replace(f"{{{name}}}", value)
    programs["demos.js SCORE_SRC"] = score
    programs["demos.js MATCH_ARMS"] = "\n".join(
        [*lines("MATCH_HEAD"), *arms, *lines("MATCH_TAIL")]
    )
    for name in ("CAPS_SRC", "BLOCKS_SRC"):
        programs[f"demos.js {name}"] = "\n".join(lines(name))
    return programs


def build_examples(verify: bool) -> None:
    items = []
    for path in sorted((SHARED / "examples").glob("*.geno")):
        key = path.stem.split("-", 1)[1]
        source = path.read_text()
        blurb = ""
        for line in source.splitlines():
            if line.startswith("//"):
                blurb += (" " if blurb else "") + line[2:].strip()
            else:
                break
        items.append(
            {
                "id": key,
                "title": EXAMPLE_TITLES.get(key, key.title()),
                "blurb": blurb,
                "source": source,
            }
        )
        if verify:
            verify_program(f"example {path.name}", source)
    if verify:
        for name, source in page_programs().items():
            verify_program(name, source)
    out = SHARED / "js" / "examples.js"
    out.write_text(
        "/* Generated by website/build.py from website/shared/examples/*.geno. Do not edit. */\n"
        "window.GenoExamples = "
        + json.dumps(items, indent=1, ensure_ascii=False)
        + ";\n"
    )
    print(
        f"examples {out.relative_to(REPO)}  {len(items)} programs{' (verified)' if verify else ''}"
    )


# --------------------------------------------------------------------------
# 3. Blog
# --------------------------------------------------------------------------
@dataclass
class Post:
    slug: str
    title: str
    date: date
    author: str
    summary: str
    number: int
    tags: list[str] = field(default_factory=list)
    kicker: str = ""
    body: str = ""
    reading_minutes: int = 1

    @property
    def date_long(self) -> str:
        return f"{self.date:%B} {self.date.day}, {self.date.year}"

    @property
    def date_short(self) -> str:
        return self.date.strftime("%Y-%m-%d")


FRONT = re.compile(r"^\s*<!--(.*?)-->\s*", re.S)


def load_posts() -> list[Post]:
    posts = []
    for path in sorted((SHARED / "posts").glob("*.html")):
        text = path.read_text()
        m = FRONT.match(text)
        if not m:
            raise SystemExit(f"{path.name}: missing front matter comment")
        meta = {}
        for line in m.group(1).strip().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        body = text[m.end() :].strip()
        words = len(re.sub(r"<[^>]+>", " ", body).split())
        posts.append(
            Post(
                slug=meta.get("slug", path.stem),
                title=meta["title"],
                date=date.fromisoformat(meta["date"]),
                author=meta.get("author", "David Iach"),
                summary=meta.get("summary", ""),
                number=int(meta.get("number", "0")),
                tags=[t.strip() for t in meta.get("tags", "").split(",") if t.strip()],
                kicker=meta.get("kicker", ""),
                body=body,
                reading_minutes=max(1, round(words / 230)),
            )
        )
    posts.sort(key=lambda p: (p.date, p.number), reverse=True)
    return posts


def toc(body: str) -> tuple[str, str]:
    """Give each <h2> an id and return (body, toc_items_html)."""
    items = []

    def repl(m: re.Match) -> str:
        text = re.sub(r"<[^>]+>", "", m.group(2))
        slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
        items.append(f'<li><a href="#{slug}">{html.escape(text)}</a></li>')
        return f'<h2 id="{slug}"{m.group(1)}>{m.group(2)}</h2>'

    body = re.sub(r"<h2([^>]*)>(.*?)</h2>", repl, body)
    return body, "\n".join(items)


def fill(template: str, values: dict[str, str]) -> str:
    def repl(m: re.Match) -> str:
        key = m.group(1)
        if key not in values:
            raise SystemExit(f"template placeholder {{{{{key}}}}} has no value")
        return values[key]

    return re.sub(r"\{\{(\w+)\}\}", repl, template)


def post_values(p: Post, prev: Post | None, nxt: Post | None) -> dict[str, str]:
    body, toc_items = toc(p.body)
    # Cards come from og-images.cjs; a post without one shares the site card.
    card = SITE / "blog" / "og" / f"{p.slug}.png"
    return {
        "site_url": SITE_URL,
        "og_image": f"{SITE_URL}/blog/og/{p.slug}.png"
        if card.exists()
        else f"{SITE_URL}/og.png",
        "title": html.escape(p.title),
        "slug": p.slug,
        "summary": html.escape(p.summary),
        "author": html.escape(p.author),
        "date_long": p.date_long,
        "date_short": p.date_short,
        "number": f"{p.number:03d}",
        "kicker": html.escape(p.kicker or (p.tags[0].title() if p.tags else "Notes")),
        "tags": " ".join(f'<span class="tag">{html.escape(t)}</span>' for t in p.tags),
        "reading": f"{p.reading_minutes} min read",
        "body": body,
        "toc": toc_items,
        "prev_link": (
            f'<a class="pager-prev" href="{prev.slug}.html"><span>Older</span>{html.escape(prev.title)}</a>'
            if prev
            else "<span></span>"
        ),
        "next_link": (
            f'<a class="pager-next" href="{nxt.slug}.html"><span>Newer</span>{html.escape(nxt.title)}</a>'
            if nxt
            else "<span></span>"
        ),
    }


def published_at(p: Post) -> datetime:
    """Noon UTC on the post's date, plus one minute per post number, so posts
    that share a date keep their number order in feed readers."""
    return datetime(
        p.date.year, p.date.month, p.date.day, 12, tzinfo=timezone.utc
    ) + timedelta(minutes=p.number)


def rss(posts: list[Post]) -> str:
    base = f"{SITE_URL}/blog"
    items = []
    for p in posts:
        dt = published_at(p)
        items.append(
            "  <item>\n"
            f"    <title>{html.escape(p.title)}</title>\n"
            f"    <link>{base}/{p.slug}.html</link>\n"
            f"    <guid>{base}/{p.slug}.html</guid>\n"
            f"    <pubDate>{format_datetime(dt)}</pubDate>\n"
            f"    <description>{html.escape(p.summary)}</description>\n"
            "  </item>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n<channel>\n'
        "  <title>Geno</title>\n"
        f"  <link>{base}/</link>\n"
        f'  <atom:link href="{base}/feed.xml" rel="self" type="application/rss+xml"/>\n'
        "  <description>Notes, releases and design writing from the Geno project.</description>\n"
        "  <language>en</language>\n" + "\n".join(items) + "\n</channel>\n</rss>\n"
    )


def sitemap(posts: list[Post], docs: list[str]) -> str:
    urls = [f"{SITE_URL}/", f"{SITE_URL}/playground.html", f"{SITE_URL}/blog/"]
    urls += [f"{SITE_URL}/blog/{p.slug}.html" for p in posts]
    urls += [f"{SITE_URL}/{d}" for d in docs]
    rows = "\n".join(f"  <url><loc>{u}</loc></url>" for u in urls)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{rows}\n</urlset>\n"
    )


def build_blog() -> list[Post]:
    posts = load_posts()
    tdir = SITE / "_templates"
    out = SITE / "blog"
    out.mkdir(parents=True, exist_ok=True)
    post_t = (tdir / "post.html").read_text()
    index_t = (tdir / "blog.html").read_text()
    # Row and card fragments are joined with "\n", so drop their final newline.
    row_t = (tdir / "blog-row.html").read_text().rstrip("\n")
    card_t = (tdir / "blog-card.html").read_text().rstrip("\n")
    for i, p in enumerate(posts):
        older = posts[i + 1] if i + 1 < len(posts) else None
        newer = posts[i - 1] if i > 0 else None
        (out / f"{p.slug}.html").write_text(fill(post_t, post_values(p, older, newer)))
    rows = "\n".join(fill(row_t, post_values(p, None, None)) for p in posts)
    (out / "index.html").write_text(
        fill(index_t, {"site_url": SITE_URL, "rows": rows, "count": str(len(posts))})
    )
    (out / "feed.xml").write_text(rss(posts))
    landing = SITE / "index.html"
    cards = "\n".join(fill(card_t, post_values(p, None, None)) for p in posts[:3])
    text = landing.read_text()
    new, n = re.subn(
        r"(<!-- blog:latest -->).*?(<!-- /blog:latest -->)",
        lambda m: m.group(1) + "\n" + cards + "\n" + m.group(2),
        text,
        flags=re.S,
    )
    if n:
        landing.write_text(new)
    print(f"blog     {len(posts)} posts")
    return posts


# --------------------------------------------------------------------------
# 4. Docs
# --------------------------------------------------------------------------
GITHUB = "https://github.com/davidiach/geno-lang"
# Sections of docs/INDEX.md listed under "Start here" on every docs page.
DOCS_NAV_SECTIONS = ("Getting Started", "Reference")


def doc_pages() -> dict[str, str]:
    """Repository Markdown path -> site path, for every page the site hosts:
    all of docs/ (INDEX.md becomes docs/index.html) and the changelog."""
    pages = {}
    for path in sorted((REPO / "docs").rglob("*.md")):
        rel = path.relative_to(REPO).as_posix()
        pages[rel] = (
            "docs/index.html"
            if rel == "docs/INDEX.md"
            else rel[: -len(".md")] + ".html"
        )
    pages["CHANGELOG.md"] = "docs/changelog.html"
    return pages


def site_href(target: str, page: str) -> str:
    """Relative link from site page ``page`` to site path ``target``."""
    rel = posixpath.relpath(target, posixpath.dirname(page) or ".")
    if rel.endswith("index.html"):
        rel = rel[: -len("index.html")] or "./"
    return rel


def doc_link(source: str, page: str, pages: dict[str, str]) -> Callable[[str], str]:
    """Map a link in Markdown file ``source`` to the site, or to GitHub when the
    target is not a hosted page."""
    blob = f"{GITHUB}/blob/main/"

    def link(url: str) -> str:
        if url.startswith(blob):
            url_path, _, frag = url[len(blob) :].partition("#")
            if url_path in pages:
                return site_href(pages[url_path], page) + (f"#{frag}" if frag else "")
            return url
        if re.match(r"^[a-z][a-z0-9+.-]*:|^#|^//", url):
            return url
        url_path, _, frag = url.partition("#")
        target = posixpath.normpath(posixpath.join(posixpath.dirname(source), url_path))
        if target.startswith(".."):
            return url
        suffix = f"#{frag}" if frag else ""
        if target in pages:
            return site_href(pages[target], page) + suffix
        kind = "tree" if (REPO / target).is_dir() else "blob"
        return f"{GITHUB}/{kind}/main/{target}{suffix}"

    return link


def doc_sections(
    pages: dict[str, str],
) -> tuple[dict[str, str], list[tuple[str, str, str]]]:
    """Read docs/INDEX.md: the section each linked page sits under, and the
    entries of DOCS_NAV_SECTIONS as (section, title, repository path)."""
    section_of: dict[str, str] = {}
    nav: list[tuple[str, str, str]] = []
    section = ""
    for line in (REPO / "docs" / "INDEX.md").read_text().splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        m = re.match(r"^- \[([^\]]+)\]\(([^)#]+)\)", line)
        if not m:
            continue
        target = posixpath.normpath(posixpath.join("docs", m.group(2)))
        if target not in pages:
            continue
        section_of.setdefault(target, section)
        if section in DOCS_NAV_SECTIONS:
            nav.append((section, m.group(1), target))
    return section_of, nav


def build_docs() -> list[str]:
    if str(SITE) not in sys.path:
        sys.path.insert(0, str(SITE))
    from md_render import render  # website/md_render.py, next to this script

    pages = doc_pages()
    section_of, nav = doc_sections(pages)
    template = (SITE / "_templates" / "doc.html").read_text()
    out_dir = SITE / "docs"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    for source, page in pages.items():
        doc = render((REPO / source).read_text(), link=doc_link(source, page, pages))
        depth = page.count("/")
        root = "../" * depth
        section = section_of.get(source) or (
            "Changelog" if source == "CHANGELOG.md" else "Documentation"
        )
        toc = [h for h in doc.headings if h.level == 2]
        page_toc = ""
        if len(toc) > 1:
            items = "\n".join(
                f'        <li><a href="#{h.id}">{html.escape(h.text)}</a></li>'
                for h in toc
            )
            page_toc = f'      <p class="toc-h">On this page</p>\n      <ol>\n{items}\n      </ol>'
        nav_items = "\n".join(
            f'        <li><a href="{site_href(pages[target], page)}"'
            + (' aria-current="page"' if target == source else "")
            + f">{html.escape(title)}</a></li>"
            for _, title, target in nav
        )
        title = doc.title or posixpath.basename(source)[: -len(".md")]
        values = {
            "site_url": SITE_URL,
            "root": root,
            "path": page[: -len("index.html")] if page.endswith("index.html") else page,
            "title": html.escape(title),
            "description": html.escape(doc.description or title),
            "section": html.escape(section),
            "section_upper": html.escape(section.upper()),
            "source": html.escape(source),
            "source_url": f"{GITHUB}/blob/main/{source}",
            "page_toc": page_toc,
            "docs_nav": nav_items,
            "body": doc.html,
        }
        target = SITE / page
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(fill(template, values))
    print(f"docs     {len(pages)} pages")
    return [
        p[: -len("index.html")] if p.endswith("index.html") else p
        for p in pages.values()
    ]


def build_llms_txt() -> str:
    """Build ``website/llms.txt`` from ``geno/_version.py`` and ``docs/llm-prompting.md``."""
    version_src = (REPO / "geno" / "_version.py").read_text(encoding="utf-8")
    version_match = re.search(r'__version__\s*=\s*"([^"]+)"', version_src)
    if not version_match:
        raise SystemExit("geno/_version.py: could not locate __version__")
    version = version_match.group(1)
    minor = ".".join(version.split(".")[:2])

    guide = (REPO / "docs" / "llm-prompting.md").read_text(encoding="utf-8")
    marker = "## System Prompt Essentials"
    if marker not in guide:
        raise SystemExit(
            "docs/llm-prompting.md: missing System Prompt Essentials section"
        )
    section = guide[guide.index(marker) :]
    rules_match = re.search(r"```\n(.*?)```", section, re.S)
    if not rules_match:
        raise SystemExit(
            "docs/llm-prompting.md: missing fenced rules block under System Prompt Essentials"
        )
    rules = rules_match.group(1).strip()

    return (
        "# Geno\n\n"
        f"> Geno {version} is a statically typed, functional-first programming language "
        "for reliable small programs written with LLMs. It features executable "
        "`example` clauses, `requires`/`ensures` contracts, explicit `end` block "
        "boundaries, algebraic data types, capability-gated effects, and compilation "
        "to Python and JavaScript.\n\n"
        "## Documentation\n\n"
        f"- [Getting Started]({SITE_URL}/docs/guide/getting-started.html): Install Geno and build a first project\n"
        f"- [Language Tour]({SITE_URL}/docs/guide/language-tour.html): Core syntax, types, ADTs, traits, and error handling\n"
        f"- [Language Specification v{minor}]({SITE_URL}/docs/spec/v{minor}.html): Normative language contract\n"
        f"- [Machine-Readable Spec (spec.json)]({GITHUB}/blob/main/spec.json): Grammar, builtins, diagnostics, and targets in JSON\n"
        f"- [LLM Prompting Guide]({SITE_URL}/docs/llm-prompting.html): Detailed prompting patterns and repair guidance\n"
        f"- [Capabilities Reference]({SITE_URL}/docs/reference/capabilities.html): Capability flags, isolation, and security boundaries\n"
        f"- [Common Pitfalls]({SITE_URL}/docs/reference/common-pitfalls.html): Frequent mistakes and how Geno diagnostics fix them\n"
        f"- [Supported Targets]({SITE_URL}/docs/SUPPORTED_TARGETS.html): Builtin availability across python-cli, node-cli, browser, and python-hosted\n"
        f"- [Interactive Playground]({SITE_URL}/playground.html): Run the real Geno {version} CLI in the browser via WebAssembly\n\n"
        "## CLI Quick Reference\n\n"
        "- `geno check <file>` — Type-check and report diagnostics with fixes (`--fix` applies machine fixes)\n"
        "- `geno test <file>` — Run every `example` clause and `test` block (`--backend python|js|all`, `--properties`)\n"
        "- `geno run <file>` — Run in an isolated process (`--cap fs,http,...` grants explicit capabilities)\n"
        "- `geno compile <file> -o app.py` / `--target js -o app.js` — Compile to standalone Python or JavaScript\n"
        "- `geno build <file> -o dist/` — Build a static browser app (`--single-file` for one HTML file)\n"
        "- `geno fmt <file>` — Format source code canonically\n\n"
        "## Essential Syntax Rules\n\n"
        f"{rules}\n"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--verify",
        action="store_true",
        help="check and test every program the site shows with the local geno",
    )
    ap.add_argument(
        "--no-bundle", action="store_true", help="skip the playground bundle"
    )
    args = ap.parse_args()
    if not args.no_bundle:
        build_bundle()
    build_examples(args.verify)
    posts = build_blog()
    docs = build_docs()
    (SITE / "llms.txt").write_text(build_llms_txt(), encoding="utf-8")
    (SITE / "sitemap.xml").write_text(sitemap(posts, docs))
    (SITE / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\n\nSitemap: {SITE_URL}/sitemap.xml\n"
    )


if __name__ == "__main__":
    main()
