"""Build the changelog pages under site/ from CHANGELOG.md.

CHANGELOG.md is the single source for release notes: the Release workflow
publishes each section to GitHub Releases, and this script renders the same
sections as `/changelog/` (pt-BR chrome) and `/en/changelog/` (English chrome).
Entry text stays English, matching the repository changelog.

    uv run python scripts/build_changelog_page.py
    uv run python scripts/build_changelog_page.py --check
"""

from __future__ import annotations

import argparse
import html
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = ROOT / "CHANGELOG.md"
OUTPUTS = {
    "pt": ROOT / "site" / "changelog" / "index.html",
    "en": ROOT / "site" / "en" / "changelog" / "index.html",
}
REPO = "https://github.com/1cadumagalhaes/kuno"
SITE = "https://kuno.cadumagalhaes.dev"

RELEASE_HEADING = re.compile(r"^## \[(?P<version>[^\]]+)\](?: - (?P<date>\d{4}-\d{2}-\d{2}))?$")
SECTION_HEADING = re.compile(r"^### (.+)$")
ITEM = re.compile(r"^- (.+)$")
INLINE = re.compile(r"`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\(([^)]+)\)")

STAR_SVG = (
    '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">'
    '<path d="M8 1.1l2.1 4.26 4.7.68-3.4 3.32.8 4.68L8 11.84l-4.2 2.2.8-4.68L1.2 6.04l4.7-.68z"/></svg>'
)
GITHUB_SVG = (
    '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">'
    '<path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49'
    "-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 "
    "2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 "
    "2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 "
    "2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8"
    'c0-4.42-3.58-8-8-8Z"/></svg>'
)


@dataclass(frozen=True)
class Release:
    version: str
    date: str | None
    sections: tuple[tuple[str, tuple[str, ...]], ...]


@dataclass(frozen=True)
class PageStrings:
    lang: str
    lang_code: str
    assets: str
    css: str
    home: str
    lang_href: str
    lang_aria: str
    brand_aria: str
    nav_aria: str
    nav_home: str
    nav_changelog: str
    star_aria: str
    meta_description: str
    og_locale: str
    og_locale_alt: str
    og_image: str
    og_image_alt: str
    heading: str
    intro: str
    release_link: str
    footer_tagline: str
    footer_top: str


PAGES = {
    "pt": PageStrings(
        lang="pt-BR",
        lang_code="en",
        assets="../assets",
        css="../styles.css",
        home="../",
        lang_href="../en/changelog/",
        lang_aria="Read this page in English",
        brand_aria="Kuno, início",
        nav_aria="Navegação principal",
        nav_home="Início",
        nav_changelog="Changelog",
        star_aria="Dar star no Kuno no GitHub",
        meta_description="O que mudou em cada versão do Kuno, com as notas de lançamento publicadas no GitHub Releases.",
        og_locale="pt_BR",
        og_locale_alt="en",
        og_image="og-pt.png",
        og_image_alt="Cartão do Kuno com a frase Seu cluster. Uma tecla. e uma captura da lista de pods no terminal",
        heading="Changelog",
        intro=(
            "O que mudou em cada versão do Kuno. As notas vêm do CHANGELOG.md do repositório, "
            f'o mesmo texto publicado em cada <a href="{REPO}/releases">GitHub Release</a>.'
        ),
        release_link="GitHub Release",
        footer_tagline="Kubernetes open source, mais perto do terminal.",
        footer_top="Voltar ao topo",
    ),
    "en": PageStrings(
        lang="en",
        lang_code="pt-BR",
        assets="../../assets",
        css="../../styles.css",
        home="../../",
        lang_href="../../changelog/",
        lang_aria="Ler esta página em português",
        brand_aria="Kuno home",
        nav_aria="Main navigation",
        nav_home="Home",
        nav_changelog="Changelog",
        star_aria="Star Kuno on GitHub",
        meta_description="What changed in each Kuno release, with the release notes published on GitHub Releases.",
        og_locale="en_US",
        og_locale_alt="pt_BR",
        og_image="og-en.png",
        og_image_alt="Kuno card reading Your cluster. One keystroke. above a terminal capture of the pod list",
        heading="Changelog",
        intro=(
            "What changed in each Kuno release. Entries come from the repository's CHANGELOG.md, "
            f'the same notes published on each <a href="{REPO}/releases">GitHub Release</a>.'
        ),
        release_link="GitHub Release",
        footer_tagline="Open-source Kubernetes, closer to the terminal.",
        footer_top="Back to top",
    ),
}


def render_inline(text: str) -> str:
    """Render the small markdown subset used by CHANGELOG.md."""
    parts: list[str] = []
    position = 0
    for match in INLINE.finditer(text):
        parts.append(html.escape(text[position : match.start()]))
        code, bold, label, href = match.groups()
        if code is not None:
            parts.append(f"<code>{html.escape(code)}</code>")
        elif bold is not None:
            parts.append(f"<strong>{html.escape(bold)}</strong>")
        else:
            parts.append(f'<a href="{html.escape(href, quote=True)}">{html.escape(label)}</a>')
        position = match.end()
    parts.append(html.escape(text[position:]))
    return "".join(parts)


def parse_releases(text: str) -> list[Release]:
    """Parse CHANGELOG.md headings, sections and bullets, failing on unknown lines."""
    releases: list[Release] = []
    version: str | None = None
    date: str | None = None
    sections: list[tuple[str, list[str]]] = []

    def finish() -> None:
        if version is not None:
            releases.append(
                Release(
                    version,
                    date,
                    tuple((title, tuple(items)) for title, items in sections),
                )
            )

    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()
        if not line or line == "# Changelog":
            continue
        release_match = RELEASE_HEADING.match(line)
        if release_match:
            finish()
            version = release_match.group("version")
            date = release_match.group("date")
            sections = []
            continue
        if version is None:
            raise ValueError(f"CHANGELOG.md:{number}: content before the first release heading")
        section_match = SECTION_HEADING.match(line)
        if section_match:
            sections.append((section_match.group(1), []))
            continue
        item_match = ITEM.match(line)
        if item_match:
            if not sections:
                raise ValueError(f"CHANGELOG.md:{number}: bullet outside a section")
            sections[-1][1].append(item_match.group(1))
            continue
        raise ValueError(f"CHANGELOG.md:{number}: unsupported markdown line: {line!r}")
    finish()
    return releases


def render_releases(releases: list[Release], strings: PageStrings) -> str:
    blocks: list[str] = []
    for release in releases:
        anchor = f"v{release.version}"
        tag = f"{REPO}/releases/tag/{anchor}"
        date_html = f'<time datetime="{release.date}">{release.date}</time>' if release.date else ""
        sections_html: list[str] = []
        for title, items in release.sections:
            rows = "\n".join(f"              <li>{render_inline(item)}</li>" for item in items)
            sections_html.append(
                f"            <h3>{html.escape(title)}</h3>\n            <ul>\n{rows}\n            </ul>"
            )
        heading_id = f"release-{release.version}"
        blocks.append(
            f"""        <article class="release" id="{anchor}" aria-labelledby="{heading_id}">
          <header class="release-head">
            <h2 id="{heading_id}">{anchor}</h2>
            {date_html}
            <a href="{tag}">{strings.release_link}</a>
          </header>
          <div class="release-notes">
{chr(10).join(sections_html)}
          </div>
        </article>"""
        )
    return "\n".join(blocks)


def render_page(strings: PageStrings, releases: list[Release]) -> str:
    lang = "pt" if strings.lang == "pt-BR" else "en"
    canonical = f"{SITE}/changelog/" if lang == "pt" else f"{SITE}/en/changelog/"
    title = "Changelog · Kuno"
    return f"""<!doctype html>
<html lang="{strings.lang}">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="theme-color" content="#f8f9fb">
    <meta name="description" content="{strings.meta_description}">
    <title>{title}</title>
    <link rel="icon" type="image/svg+xml" href="{strings.assets}/kuno-mark.svg">
    <link rel="canonical" href="{canonical}">
    <link rel="alternate" hreflang="pt-BR" href="{SITE}/changelog/">
    <link rel="alternate" hreflang="en" href="{SITE}/en/changelog/">
    <link rel="alternate" hreflang="x-default" href="{SITE}/changelog/">
    <meta property="og:type" content="website">
    <meta property="og:site_name" content="Kuno">
    <meta property="og:locale" content="{strings.og_locale}">
    <meta property="og:locale:alternate" content="{strings.og_locale_alt}">
    <meta property="og:title" content="{title}">
    <meta property="og:description" content="{strings.meta_description}">
    <meta property="og:url" content="{canonical}">
    <meta property="og:image" content="{SITE}/assets/{strings.og_image}">
    <meta property="og:image:width" content="1200">
    <meta property="og:image:height" content="630">
    <meta property="og:image:alt" content="{strings.og_image_alt}">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:title" content="{title}">
    <meta name="twitter:description" content="{strings.meta_description}">
    <meta name="twitter:image" content="{SITE}/assets/{strings.og_image}">
    <link rel="stylesheet" href="{strings.css}">
  </head>
  <body>
    <header class="site-header page-frame">
      <a class="brand" href="{strings.home}" aria-label="{strings.brand_aria}">
        <img src="{strings.assets}/kuno-mark.svg" alt="" width="36" height="36">
        <span>Kuno</span>
      </a>
      <nav aria-label="{strings.nav_aria}">
        <a class="nav-section" href="{strings.home}">{strings.nav_home}</a>
        <a class="nav-section" href="./" aria-current="page">{strings.nav_changelog}</a>
        <a class="nav-star" href="{REPO}" aria-label="{strings.star_aria}">
          {STAR_SVG}
          <span>Star</span>
        </a>
        <a class="nav-github" href="{REPO}">
          {GITHUB_SVG}
          <span>GitHub</span>
        </a>
        <a class="lang-switch" href="{strings.lang_href}" hreflang="{strings.lang_code}" lang="{strings.lang_code}" aria-label="{strings.lang_aria}">{"EN" if lang == "pt" else "PT"}</a>
      </nav>
    </header>

    <main id="top">
      <section class="changelog-page page-frame" aria-labelledby="changelog-title">
        <div class="changelog-intro">
          <h1 id="changelog-title">{strings.heading}</h1>
          <p>{strings.intro}</p>
        </div>
        <div class="changelog-list">
{render_releases(releases, strings)}
        </div>
      </section>
    </main>

    <footer class="site-footer page-frame">
      <a class="brand" href="{strings.home}"><img src="{strings.assets}/kuno-mark.svg" alt="" width="32" height="32"><span>Kuno</span></a>
      <p>{strings.footer_tagline}</p>
      <a href="#top">{strings.footer_top}</a>
    </footer>
  </body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail when committed pages are stale")
    args = parser.parse_args()

    releases = parse_releases(CHANGELOG.read_text(encoding="utf-8"))
    if not releases:
        print("CHANGELOG.md has no releases", file=sys.stderr)
        return 1

    stale: list[Path] = []
    for lang, path in OUTPUTS.items():
        content = render_page(PAGES[lang], releases)
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                stale.append(path)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)}")

    if stale:
        for path in stale:
            print(
                f"stale: {path.relative_to(ROOT)}; run scripts/build_changelog_page.py",
                file=sys.stderr,
            )
        return 1
    if args.check:
        print(f"changelog pages up to date ({len(releases)} releases)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
