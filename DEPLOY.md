# GitHub Pages deployment

`.github/workflows/pages.yml` deploys the static `site/` directory on pushes to `main` and on manual dispatch. It checks that the Portuguese and English page structures stay aligned and that the generated changelog pages are current, uploads `site/` as the Pages artifact, then deploys it. No build runs at deploy time; the changelog pages are committed from `scripts/build_changelog_page.py`.

## Repository setup

In the repository, **Settings → Pages** has **Build and deployment → Source** set to **GitHub Actions** and the custom domain `kuno.cadumagalhaes.dev`. The custom domain lives in the repository's Pages settings; with an Actions-deployed artifact there is no `CNAME` file in `site/`.

`https://cadumagalhaes.dev/kuno/` (the old project-site path) redirects to `https://kuno.cadumagalhaes.dev/` at the domain/Cloudflare level.

The expected URLs are `https://kuno.cadumagalhaes.dev/` (Portuguese), `https://kuno.cadumagalhaes.dev/en/` (English), and the changelog at `https://kuno.cadumagalhaes.dev/changelog/` and `https://kuno.cadumagalhaes.dev/en/changelog/`. Canonical, `hreflang`, Open Graph, Twitter and sitemap URLs all use that host.

## Verify a deployment

Merge to `main` or run **Actions → Deploy GitHub Pages → Run workflow**. Confirm the run passes the parity check and deploy job, then open both URLs and check representative CSS, JS, SVG and PNG assets. The deploy job's `github-pages` environment URL is another useful check.

## Path-specific notes

- `site/robots.txt` deploys at `https://kuno.cadumagalhaes.dev/robots.txt`, the root of the subdomain, so crawlers do read it for this site.
- `site/llms.txt` deploys at `https://kuno.cadumagalhaes.dev/llms.txt`, also at the domain-root convention.
- Keep the trailing slashes (`/` and `/en/`). GitHub Pages serves directory index pages; `/en` redirects (301) to `/en/`, and canonical URLs use the slash form.
- `.nojekyll` is unnecessary here: the Actions Pages artifact is deployed as static content without a Jekyll build, and the site has no Jekyll/underscore-prefixed content to preserve.
- OG cards are committed at fixed names (`assets/og-pt.png`, `assets/og-en.png`). If regenerated content appears stale after deploy, allow for browser/CDN caching; changing the filename and its references is the reliable cache-bust.
