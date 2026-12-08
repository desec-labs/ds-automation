# DS Automation

Source of <https://labs.desec.io/ds-automation/>: a table of DS automation
implementations at registries and DNS operators, and getting-started guides
for both.

## Updating the table

The table is generated from [`data/implementations.yaml`](data/implementations.yaml).
The file's header explains the format. To add or correct an entry, edit that
file and open a pull request, or [open an issue](../../issues/new).

Set `updated:` at the top of the file to the date of the change.

## Other content

- `content/decision-makers.html`: body of the one-page briefing for decision
  makers.
- `content/registries.html` and `content/dns-operators.html`: bodies of the
  two getting-started guides.

  The PDFs are printed from the resulting pages during the build.
- `content/gtld-status.html`: the dated note on gTLDs.

Each carries an `updated:` date in its header comment.

The build also renders the table as PNG images. The page does not link them.

## Building

```sh
pip install -r requirements.txt
python build.py --pdf-browser chromium   # or google-chrome; omit to skip the PDF and PNG
python -m http.server -d site
```

The site is written to `site/`. Pushes to `main` are built and deployed to
GitHub Pages by `.github/workflows/pages.yml`.
