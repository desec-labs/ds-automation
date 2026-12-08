# DS Automation

Source of <https://labs.desec.io/ds-automation/>: a table of DS automation
implementations at registries and DNS operators, and a getting-started guide
for registries.

## Updating the table

The table is generated from [`data/implementations.yaml`](data/implementations.yaml).
The file's header explains the format. To add or correct an entry, edit that
file and open a pull request, or [open an issue](../../issues/new).

Set `updated:` at the top of the file to the date of the change.

## Other content

- `content/getting-started.html`: body of the guide. The PDF is printed from
  the resulting page during the build.
- `content/gtld-status.html`: the dated note on gTLDs.

Both carry an `updated:` date in their header comment.

The build also renders the table as PNG images. The page does not link them.

## Building

```sh
pip install -r requirements.txt
python build.py --pdf-browser chromium   # or google-chrome; omit to skip the PDF and PNG
python -m http.server -d site
```

The site is written to `site/`. Pushes to `main` are built and deployed to
GitHub Pages by `.github/workflows/pages.yml`.
