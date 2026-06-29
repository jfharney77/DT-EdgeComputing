# GitHub Deployment — DT-EdgeComputing

This project is **documentation**: `ARCHITECTURE.md`, `USE_CASE.md`, plus `assets/` and
`specs/`. There is no application to run — "deploy on GitHub" means publishing the docs as
a **GitHub Pages** site so they're browsable with rendered diagrams.

---

## 1. Prerequisites
- Own GitHub repo: `gh repo create DT-EdgeComputing --source=. --private --push`
- **Settings → Pages → Source: GitHub Actions**

## 2. Easiest path — Jekyll (built-in Markdown rendering)

GitHub Pages renders Markdown via Jekyll with zero build code. Add a minimal `_config.yml`
at the repo root:
```yaml
title: DT Edge Computing
theme: jekyll-theme-cayman
```
Add an `index.md` (or symlink/copy `ARCHITECTURE.md` to `index.md`) so the site has a home
page, then:
```yaml
# .github/workflows/pages.yml
name: Deploy docs to Pages
on: { push: { branches: [main] } }
permissions: { contents: read, pages: write, id-token: write }
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/configure-pages@v5
      - uses: actions/jekyll-build-pages@v1
      - uses: actions/upload-pages-artifact@v3
  deploy:
    needs: build
    runs-on: ubuntu-latest
    environment: { name: github-pages, url: '${{ steps.deployment.outputs.page_url }}' }
    steps: [ { id: deployment, uses: actions/deploy-pages@v4 } ]
```

Docs land at `https://<user>.github.io/DT-EdgeComputing/`, with `ARCHITECTURE.md` →
`/ARCHITECTURE.html`, etc.

## 3. Nicer path — MkDocs Material (optional)

For a sidebar/nav and search, add `mkdocs.yml` + `pip install mkdocs-material`, point its
`nav` at the markdown files, and replace the build step with `mkdocs build` →
upload `site/`.

## 4. Notes
- Reference images with **relative** paths (`assets/diagram.png`) so they resolve under the
  Pages subpath.
- If you just want the docs readable without a site, GitHub already renders `.md` files in
  the repo — Pages is only needed for a polished, linkable site.
