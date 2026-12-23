# Geno website

The Geno website: a landing page set as a component datasheet, a full-size
playground, the documentation and a blog. Everything is static HTML, CSS and
JavaScript with no build-time dependencies beyond Python's standard library.

| Path | What |
|---|---|
| `index.html` | Landing page. Figure 1 replays a model writing a function, failing an example, repairing it and shipping it. |
| `playground.html` | Full-size playground (the same component as the landing page's section). |
| `docs/` | Rendered from the repository's `docs/**/*.md` and `CHANGELOG.md` by `build.py`; not committed. |
| `blog/` | Generated from `shared/posts/` by `build.py`, with an RSS feed. `blog/og/` holds each post's social card. |
| `llms.txt` | Generated from `geno/_version.py` and `docs/llm-prompting.md` by `build.py` for coding agents and LLM tools. |
| `404.html` | Not-found page for GitHub Pages. |
| `assets/` | Site stylesheet, page scripts and the self-hosted fonts (`assets/fonts/`, SIL OFL 1.1). |
| `shared/` | Playground runtime, demos, highlighter, examples, posts, brand marks. |
| `_templates/` | Blog and docs templates used by `build.py`. |
| `md_render.py` | The small Markdown renderer `build.py` uses for the docs. |
| `og-images.cjs` | Renders the per-post social cards in `blog/og/`. |
| `favicon.ico`, `apple-touch-icon.png` | Icons for browsers and home screens that do not use the SVG mark. |

## The playground runs the real compiler

`shared/js/runtime-worker.js` loads [Pyodide](https://pyodide.org) (CPython
compiled to WebAssembly) in a Web Worker, unpacks the `geno` package from
`shared/playground/geno.zip`, and calls the real CLI's `main()` for
`geno test -v`, `geno run`, `geno check` and `geno compile`. Nothing is
reimplemented in JavaScript, and nothing is sent to a server.

The bundle is built from `geno/` by `build.py` and is not committed, so it can
never drift from the toolchain it claims to be.

## Build and preview

```bash
python3 website/build.py --verify   # bundle + examples + blog + docs; checks/tests every program shown
python3 -m http.server -d website 8000
# open http://localhost:8000/
```

`build.py` steps:

1. Zips `geno/` (without tests) into `shared/playground/geno.zip`.
2. Generates `shared/js/examples.js` from `shared/examples/*.geno`. With
   `--verify` each example, and each program in `index.html` and `demos.js`,
   must pass `geno check` and `geno test`.
3. Renders `shared/posts/*.html` into `blog/` through `_templates/`, writes an
   RSS feed, and refreshes the "latest posts" block between
   `<!-- blog:latest -->` markers on the landing page.
4. Renders every Markdown file under `docs/`, plus `CHANGELOG.md`, into
   `website/docs/` through `_templates/doc.html` (`docs/INDEX.md` becomes the
   docs home page), and writes `sitemap.xml`. Links between hosted pages stay
   on the site; links to anything else go to GitHub. The "Start here" list on
   every docs page is the Getting Started and Reference sections of
   `docs/INDEX.md`.

Generated blog pages are committed so the site works without a build. The docs
pages are not: like the bundle, they are rebuilt from the repository on every
deploy, so they cannot drift from `docs/`.

`md_render.py` covers the Markdown the docs use: headings, paragraphs, fenced
code, pipe tables, nested and task lists, block quotes, emphasis and links.
Raw HTML is escaped and HTML comments are left out. `geno/tests/test_website_build_script.py` renders the
whole docs tree and fails on unrendered Markdown or a broken link or anchor
between docs pages.

### Self-hosting Pyodide

The runtime loads Pyodide 0.26.4 from `cdn.jsdelivr.net`. To serve it yourself,
copy the Pyodide distribution into `shared/playground/pyodide/` and add
`<meta name="geno-pyodide-base" content="shared/playground/pyodide/">`
to the pages that host a playground (or set `window.GENO_PYODIDE_BASE`).
`geno-bundle-url` and `geno-stdlib-url` override the bundle and Python
standard-library archive locations the same way.

## Deploy

`.github/workflows/website.yml` builds the site and deploys it to GitHub Pages,
leaving the build inputs (this README, `build.py`, `md_render.py`,
`og-images.cjs`, templates and post sources) out of the published artifact. It
runs only when triggered manually:

1. Settings → Pages → Source: **GitHub Actions**.
2. Actions → **website** → Run workflow.
3. Settings → Pages → Custom domain: `geno-lang.org`, then tick
   **Enforce HTTPS** once GitHub has issued the certificate.

The site is served from the root of `https://geno-lang.org`. The domain's DNS
has four `A` records for `@` pointing at GitHub Pages (`185.199.108.153`,
`185.199.109.153`, `185.199.110.153`, `185.199.111.153`) and a `CNAME` for
`www` pointing at `davidiach.github.io`. Verify the domain under the account's
Pages settings so no other repository can claim it. A workflow deploy ignores
`CNAME` files, so the custom domain lives only in the repository settings.

`SITE_URL` in `build.py` sets the canonical, Open Graph, RSS and sitemap
addresses. `index.html` and `playground.html` carry the same address by hand,
and `404.html` uses root-absolute links because it is served at any depth.

## Editing content

| What | Where |
|---|---|
| Blog posts | `shared/posts/*.html`, front matter in the leading comment, then run `build.py` |
| Post social cards | `node website/og-images.cjs` (needs Node.js and Playwright with Chromium), after changing a post's title, number, date, kicker or summary |
| Docs pages | The Markdown under `docs/`; the site picks it up on the next build |
| Playground examples | `shared/examples/NN-name.geno`; titles in `EXAMPLE_TITLES` in `build.py` |
| Hero replay | `assets/replay.js`; every printed line was captured from the 0.5.0 CLI |
| Interactive demos | `shared/js/demos.js`; same rule |
| Benchmark data | `BENCH` in `shared/js/demos.js`, from `benchmarks/RESULTS.md` |
| Landing copy | `index.html` |

## Placeholders to review

- Blog posts are bylined "David Iach" and dated 2026-10-14, the launch date.
  Change the byline or dates in each post's front matter. Posts that share a
  date are published in the feed a minute apart in number order, so feed
  readers keep their order.
- Community links point to GitHub Discussions and Issues; add chat or social
  links if the project gets them.
- The current version is written into the pages by hand; search for it when
  the next release ships.

An earlier second design direction ("Dialogue") was retired in favour of this
one; it is in the git history at commit `a28c457`.

The social card `og.png` is a 1200×630 screenshot of an HTML mock of
Figure 1's failing step; regenerate it if the replay's program changes.
