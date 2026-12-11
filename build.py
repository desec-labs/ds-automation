#!/usr/bin/env python3
"""Build the DS automation site into ./site.

Reads data/implementations.yaml and the HTML fragments in content/, and writes
  site/index.html                        implementations table and overview
  site/<guide>/index.html                the getting-started guides (see GUIDES)
  site/<guide>/<pdf>                     each guide as PDF (with --pdf-browser)
  site/<PNG_NAME>                        the table as an image (with --pdf-browser)
  site/<PNG_TABLE_ONLY_NAME>             the same without title, notes and source,
                                         with the date it was generated instead;
                                         published but not linked from the page
  site/implementations.json              the table data, normalised

Usage:  python build.py [--pdf-browser chromium] [--pdf-no-sandbox]
"""

import argparse
import html
import json
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
SITE = ROOT / "site"

LABS_URL = "https://labs.desec.io/"
SITE_URL = "https://labs.desec.io/ds-automation/"
REPO_URL = "https://github.com/desec-labs/ds-automation"
CONTACT = "support@desec.io"

# The briefing and the getting-started guides: one page per audience, body in
# content/<slug>.html.
GUIDES = [
    {
        "slug": "decision-makers",
        "pdf": "DNSSEC-and-DS-Automation-Briefing.pdf",
        "title": "DNSSEC and DS Automation for Decision Makers",
        "noun": "briefing",
        "lead": "What has changed, and what registries and DNS hosting providers can do",
        "description": "A one-page briefing for decision makers at registries and DNS hosting providers: common "
                       "objections to DNSSEC against today's evidence, and what DS automation changes.",
        "kind": "Briefing for decision makers",
        "card_title": "What has changed about DNSSEC, on one page",
        "card_text": "The common objections against today’s evidence, what DS automation changes, why algorithm "
                     "changes make it necessary, and what registries and DNS hosting providers can do.",
        "featured": True,
        "date_in_footer": True,  # the PDF has to fit one page
    },
    {
        "slug": "registries",
        "pdf": "DS-Automation-Getting-Started-Registries.pdf",
        "title": "DS Automation: Getting Started for Registries",
        "noun": "guide",
        "lead": "What to know before reading RFC&nbsp;10026 (BCP&nbsp;246)",
        "description": "What a registry should know before reading RFC 10026 (BCP 246): the building blocks, "
                       "what the BCP requires, and the choices to make beforehand.",
        "kind": "Guide for registries",
        "card_title": "What to know before reading RFC&nbsp;10026",
        "card_text": "A short primer: the building blocks, what the BCP recommends, and the choices to "
                     "think about beforehand.",
    },
    {
        "slug": "dns-operators",
        "pdf": "DS-Automation-Getting-Started-DNS-Operators.pdf",
        "title": "DS Automation: Getting Started for DNS Operators",
        "noun": "guide",
        "lead": "What to publish so that parents keep your DS records current",
        "description": "What a DNS operator needs to publish for DS automation: CDS and CDNSKEY records, "
                       "bootstrapping records and notifications, and what parents do with them.",
        "kind": "Guide for DNS operators",
        "card_title": "What to publish so that parents keep your DS records current",
        "card_text": "A short primer: the records to publish, how to tell the parent about changes, and "
                     "what the parent does with them.",
    },
]
PNG_NAME = "DS-Automation-Implementations.png"
PNG_TABLE_ONLY_NAME = "DS-Automation-Implementations-Table-Only.png"

SIDES = {
    "parent": "Parent side: registries",
    "child": "Child side: DNS operators",
}
# Remark set small under or after a side's title.
SIDE_DETAILS = {
    "parent": "grouped by platform",
}
# value -> (mark shown in the cell, text for screen readers)
VALUES = {
    "yes": ("✓", "yes"),
    "no": ("✗", "no"),
    "planned": ("(✓)", "planned"),
    "planned-no": ("(✗)", "planned without"),
    "unknown": ("?", "unknown"),
    "na": ("—", "not applicable"),
}

esc = html.escape


class DataError(SystemExit):
    def __init__(self, message):
        super().__init__(f"data/implementations.yaml: {message}")


# --------------------------------------------------------------------------
# Data


def _labels(row):
    """Per-side labels of a row; `label` applies to both sides."""
    both = row.get("label")
    return {side: row.get(side, both) for side in SIDES}


def _side_text(row, key):
    """Per-side remark of a row: `implied` (nothing extra to support on that
    side) or `not_applicable` (the row does not concern that side)."""
    raw = row.get(key) or {}
    unknown = set(raw) - set(SIDES)
    if unknown:
        raise DataError(f"row {row['id']!r}: {key!r} takes {sorted(SIDES)}, got {sorted(unknown)}")
    return {side: raw.get(side) for side in SIDES}


def _flatten_rows(raw_rows):
    """Turn the nested row definitions into a flat list in table order."""
    rows = []
    for raw in raw_rows:
        entry = {
            "id": raw["id"],
            "kind": "group" if "rows" in raw else raw.get("kind", "value"),
            "rfc": raw.get("rfc"),
            "bcp": raw.get("bcp"),
            "year": raw.get("year"),
            "hint": raw.get("hint"),
            "labels": _labels(raw),
            "implied": _side_text(raw, "implied"),
            "not_applicable": _side_text(raw, "not_applicable"),
            "group": None,
        }
        rows.append(entry)
        for sub in raw.get("rows", []):
            rows.append(
                {
                    "id": sub["id"],
                    "kind": sub.get("kind", "value"),
                    "rfc": None,
                    "bcp": None,
                    "year": None,
                    "hint": sub.get("hint"),
                    "labels": _labels(sub),
                    "implied": _side_text(sub, "implied"),
                    "not_applicable": _side_text(sub, "not_applicable"),
                    "group": raw["id"],
                }
            )
    ids = [r["id"] for r in rows]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise DataError(f"duplicate row ids: {sorted(dupes)}")
    return rows


def _normalise_cell(raw, row, where):
    """Return {'value', 'text', 'see', 'note', 'footnotes'} for one cell."""
    cell = {"value": None, "text": None, "see": None, "note": None, "footnotes": []}
    if row["kind"] == "text":
        if isinstance(raw, dict):
            if "text" not in raw or set(raw) - {"text", "see"}:
                raise DataError(f"{where}: expected plain text, or a mapping with 'text' and 'see'")
            see = raw.get("see")
            if see is not None and not re.fullmatch(r"#[a-z][a-z0-9-]*", str(see)):
                raise DataError(f"{where}: 'see' must be an anchor on the page, such as '#gtlds'")
            cell["text"], cell["see"] = str(raw["text"]), see
        else:
            cell["text"] = str(raw)
        return cell
    if isinstance(raw, dict):
        unknown = set(raw) - {"value", "note", "footnotes"}
        if unknown:
            raise DataError(f"{where}: unknown keys {sorted(unknown)}")
        value = raw.get("value")
        cell["note"] = raw.get("note")
        cell["footnotes"] = [" ".join(str(t).split()) for t in raw.get("footnotes", [])]
    else:
        value = raw
    # YAML reads bare yes/no as booleans.
    if value is True:
        value = "yes"
    elif value is False:
        value = "no"
    if value not in VALUES:
        raise DataError(f"{where}: value must be one of {sorted(VALUES)}, got {value!r}")
    cell["value"] = value
    return cell


def _group(op, groups):
    group = op.get("group")
    if group is not None and group not in groups:
        raise DataError(f"operator {op['id']!r}: group must be one of {sorted(groups)}, got {group!r}")
    return group


def _not_applicable(op, rows, cells):
    """An operator's `not_applicable` blocks: consecutive rows that do not
    apply to it, each block shown as one cell with its remark."""
    index = {r["id"]: i for i, r in enumerate(rows)}
    side_rows = [r["id"] for r in rows if r["kind"] != "group" and r["labels"][op["side"]]]
    blocks, seen = [], set()
    for block in op.get("not_applicable") or []:
        where = f"operator {op['id']!r}, not_applicable"
        unknown = set(block) - {"rows", "text"}
        if unknown:
            raise DataError(f"{where}: unknown keys {sorted(unknown)}")
        ids, text = block.get("rows") or [], block.get("text")
        if not ids or not isinstance(text, str) or not text.strip():
            raise DataError(f"{where}: needs 'rows' and 'text'")
        for row_id in ids:
            if row_id not in side_rows:
                raise DataError(f"{where}: {row_id!r} is not a {op['side']}-side row")
            row = rows[index[row_id]]
            if row["implied"][op["side"]] or row["not_applicable"][op["side"]]:
                raise DataError(f"{where}: row {row_id!r} has a remark for the whole {op['side']} side")
            if row_id in cells or row_id in seen:
                raise DataError(f"{where}: row {row_id!r} is given twice")
            seen.add(row_id)
        if [index[i] for i in ids] != list(range(index[ids[0]], index[ids[0]] + len(ids))):
            raise DataError(f"{where}: rows must follow each other in the table")
        blocks.append({"rows": list(ids), "text": text.strip(), "last": ids[-1] == side_rows[-1]})
    return blocks


def load_data(path):
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    updated = raw.get("updated")
    if not isinstance(updated, date):
        raise DataError("'updated' must be a date (YYYY-MM-DD)")

    rows = _flatten_rows(raw["rows"])
    by_id = {r["id"]: r for r in rows}

    group_names = {str(k): str(v).strip() for k, v in (raw.get("groups") or {}).items()}

    operators = []
    for op in raw["operators"]:
        if op.get("side") not in SIDES:
            raise DataError(f"operator {op.get('id')!r}: side must be one of {sorted(SIDES)}")
        cells = {}
        for row_id, value in (op.get("cells") or {}).items():
            where = f"operator {op['id']!r}, row {row_id!r}"
            if row_id not in by_id:
                raise DataError(f"{where}: no such row")
            row = by_id[row_id]
            if row["kind"] == "group":
                raise DataError(f"{where}: a group heading has no cells")
            if row["labels"][op["side"]] is None:
                raise DataError(f"{where}: row has no {op['side']}-side label")
            for key in ("implied", "not_applicable"):
                if row[key][op["side"]]:
                    raise DataError(f"{where}: row is marked {key!r} on the {op['side']} side")
            cells[row_id] = _normalise_cell(value, row, where)
        operators.append(
            {
                "id": op["id"],
                "name": op["name"],
                "detail": op.get("detail"),
                "side": op["side"],
                "group": _group(op, group_names),
                "cells": cells,
                "not_applicable": _not_applicable(op, rows, cells),
            }
        )
    # Parent-side operators first; on each side those without a group, then
    # the groups in the order they first appear. Otherwise file order.
    groups = list(dict.fromkeys((o["side"], o["group"]) for o in operators if o["group"]))
    operators.sort(key=lambda o: (list(SIDES).index(o["side"]), groups.index((o["side"], o["group"])) + 1 if o["group"] else 0))
    # A gap sets a group off from the operators before it.
    for before, op in zip([None] + operators, operators):
        op["gap"] = bool(before) and before["side"] == op["side"] and before["group"] != op["group"]

    # Number footnotes in reading order: row by row, left to right.
    notes = []
    for row in rows:
        for op in operators:
            cell = op["cells"].get(row["id"])
            if not cell:
                continue
            numbers = []
            for text in cell["footnotes"]:
                notes.append(text)
                numbers.append(len(notes))
            cell["footnotes"] = numbers

    return {"updated": updated, "rows": rows, "groups": group_names, "operators": operators, "notes": notes}


def export_json(data):
    return json.dumps(
        {
            "updated": data["updated"].isoformat(),
            "source": SITE_URL,
            "values": {k: v[1] for k, v in VALUES.items()},
            "rows": [
                {k: r[k] for k in ("id", "kind", "group", "rfc", "bcp", "year", "hint", "labels", "implied", "not_applicable")}
                for r in data["rows"]
            ],
            "groups": data["groups"],
            "operators": [
                {
                    **{k: v for k, v in op.items() if k != "gap"},
                    "not_applicable": [{k: b[k] for k in ("rows", "text")} for b in op["not_applicable"]],
                }
                for op in data["operators"]
            ],
            "notes": {str(i): text for i, text in enumerate(data["notes"], 1)},
        },
        ensure_ascii=False,
        indent=2,
    )


# --------------------------------------------------------------------------
# HTML helpers


def inline(text):
    """Escape text; `backticks` become <code>."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", esc(str(text)))


def note_html(text):
    """A cell's note. A number stays on one line with its unit, and a slash
    allows a line break after it, so '10 min/12 hrs' wraps into its two halves."""
    text = re.sub(r"(?<=\d) (?=[^\W\d])", "&nbsp;", inline(text))
    return re.sub(r"(?<!<)/(?=\w)", "/<wbr>", text)


def long_date(d):
    return f"{d.day} {d.strftime('%B %Y')}"


def rfc_link(number):
    return f'<a href="https://www.rfc-editor.org/rfc/rfc{number}">RFC&nbsp;{number}</a>'


def rfc_ref(row):
    """'RFC 10026 (BCP 246)' with links, for rows that name an RFC."""
    ref = rfc_link(row["rfc"])
    if row["bcp"]:
        ref += f' (<a href="https://www.rfc-editor.org/info/bcp{row["bcp"]}">BCP&nbsp;{row["bcp"]}</a>)'
    return ref


def label_html(row, side):
    label = inline(row["labels"][side])
    if row["hint"]:
        label += f' <span class="hint">({inline(row["hint"])})</span>'
    if row["rfc"]:
        year = f' <span class="year">{row["year"]}</span>' if row["year"] else ""
        return f'<span class="rfc">{rfc_ref(row)}{year}</span><span class="what">{label}</span>'
    return f'<span class="what">{label}</span>'


def group_cells(row, side, ops, mirrored=False):
    """Heading row of a group for one side: the heading in the label column
    and an empty cell per operator. `mirrored` puts the label last and marks
    the first cell as the edge between the sides. The band runs across the
    gap before a group of operators."""
    label_cls = f'label {"label-child " if mirrored else ""}s-{side}'
    label = f'<th scope="row" class="{label_cls}">{label_html(row, side)}</th>'
    cells = [f'<td class="s-{side}{" edge" if mirrored and i == 0 else ""}"></td>' for i in range(len(ops))]
    return cells + [label] if mirrored else [label] + cells


def group_block(row, side, columns, rows, edge=False, last=False):
    """A side on which a group has no rows: one greyed-out cell over the whole
    block (heading row and sub-rows), with the group's `not_applicable` remark."""
    cls = f"s-{side} implied empty block" + (" edge" if edge else "") + (" block-end" if last else "")
    remark = inline(row["not_applicable"][side] or "")
    return f'<td class="{cls}" colspan="{columns}" rowspan="{rows}">{remark}</td>'


def cell_html(cell, extra_class="", layout="wide"):
    classes = ["cell"] + ([extra_class] if extra_class else [])
    if cell is None:
        classes.append("empty")
        return f'<td class="{" ".join(classes)}"></td>'
    if cell["text"] is not None:
        classes.append("text")
        text = inline(cell["text"])
        if cell["see"]:
            # Like a footnote mark, but it leads to a section of the page.
            text += f'<sup class="fn fn-see"><a href="{esc(cell["see"])}" aria-label="More on this below">*</a></sup>'
        return f'<td class="{" ".join(classes)}">{text}</td>'
    mark, spoken = VALUES[cell["value"]]
    classes.append(f'v-{cell["value"]}')
    parts = [f'<span class="mark" aria-hidden="true">{mark}</span><span class="sr-only">{spoken}</span>']
    for n in cell["footnotes"]:
        parts.append(f'<sup class="fn" id="ref-{layout}-{n}"><a href="#note-{n}" aria-label="Note {n}">{n}</a></sup>')
    if cell["note"]:
        parts.append(f'<span class="note">{note_html(cell["note"])}</span>')
    return f'<td class="{" ".join(classes)}">{"".join(parts)}</td>'


def block_cell(block, extra_class):
    """Rows that do not apply to one operator: one cell over all of them, with
    the reason. The stylesheet runs the text up the cell."""
    cls = f"cell implied empty na-rows {extra_class}" + (" block-end" if block["last"] else "")
    return f'<td class="{cls}" rowspan="{len(block["rows"])}"><span>{lines_html(block["text"])}</span></td>'


def label_cell(row, side, ops, extra_class=""):
    """Row label for one side; greyed out when the row applies to none of its operators."""
    cls = f"label {extra_class}s-{side}"
    if not row["labels"][side]:
        return f'<td class="{cls} empty"></td>'
    if not row["implied"][side] and not any(row["id"] in op["cells"] for op in ops):
        cls += " empty"
    return f'<th scope="row" class="{cls}">{label_html(row, side)}</th>'


def side_cells(row, side, ops, edge=False, layout="wide"):
    """The cells of one row for the operators of one side."""
    first = " edge" if edge else ""
    # Nothing to implement on this side, or not its concern: one remark
    # across its columns.
    if row["implied"][side]:
        return [f'<td class="cell implied s-{side}{first}" colspan="{len(ops)}">{inline(row["implied"][side])}</td>']
    if row["not_applicable"][side]:
        return [f'<td class="cell implied empty s-{side}{first}" colspan="{len(ops)}">{inline(row["not_applicable"][side])}</td>']
    cells = []
    for i, op in enumerate(ops):
        cls = f"s-{side}" + (first if i == 0 else " edge" if op["gap"] else "")
        block = next((b for b in op["not_applicable"] if row["id"] in b["rows"]), None)
        if block is None:
            cells.append(cell_html(op["cells"].get(row["id"]), cls, layout))
        elif block["rows"][0] == row["id"]:
            cells.append(block_cell(block, cls))
        # The block's other rows are covered by the cell in its first row.
    return cells


def name_html(name):
    """An operator's name, possibly several TLDs separated by slashes. An
    internationalised TLD shows its A-label (xn--...) on hover. A browser does
    not break a line at "/.", so a list of two stays on one line; a longer one
    may wrap in the middle."""
    parts = str(name).split("/")
    out = []
    for part in parts:
        text = inline(part)
        if not part.isascii() and re.fullmatch(r"\.[^\s.]+", part):
            alabel = "." + part[1:].encode("idna").decode("ascii")
            text = f'<span class="idn" title="{esc(alabel)}">{text}</span>'
        out.append(text)
    middle = len(parts) // 2 if len(parts) > 2 else 0
    return "".join(("/<wbr>" if i == middle else "/") + text if i else text for i, text in enumerate(out))


def lines_html(text):
    """Text in which a line break is kept."""
    return "<br>".join(inline(line) for line in str(text).splitlines())


def side_headings(data, side, ops, mirrored=False):
    """Top heading of one side in the combined table: its title over the label
    column and the operators without a group, then each group's name over its
    operators, set off by the gap. Further lines of a group's name are set
    like an operator's detail line. `mirrored` as in group_cells."""
    spans = [[SIDES[side], sum(not op["group"] for op in ops), False]]
    for op in ops:
        if op["gap"]:
            spans.append([data["groups"][op["group"]], 0, True])
        if op["group"]:
            spans[-1][1] += 1
    spans[-1 if mirrored else 0][1] += 1  # the label column
    cells = []
    for i, (title, columns, is_group) in enumerate(spans):
        cls = f"side s-{side}" + (" side-group" if is_group else "") + (" edge" if is_group or (mirrored and i == 0) else "")
        first, *more = title.splitlines()
        if not is_group:
            more = [SIDE_DETAILS[side]] if side in SIDE_DETAILS else []
        text = inline(first) + "".join(f'<span class="detail">{inline(line)}</span>' for line in more)
        cells.append(f'<th class="{cls}" colspan="{columns}" scope="colgroup">{text}</th>')
    return cells


def operator_th(op, extra_class="", with_detail=True):
    detail = f'<span class="detail">{inline(op["detail"])}</span>' if op["detail"] and with_detail else ""
    cls = f' class="{extra_class}"' if extra_class else ""
    return f'<th scope="col"{cls}>{detail}{name_html(op["name"])}</th>'


# --------------------------------------------------------------------------
# Tables


def colgroup(first, second=None):
    """Column widths: a label column, then equally wide operator columns.
    With `second`, a second block of operators and its label column follow."""
    col = lambda op, edge=False: f'<col class="c-op{" c-edge" if edge or op["gap"] else ""}">'
    cols = ['<col class="c-label">'] + [col(op) for op in first]
    if second is not None:
        cols += [col(op, i == 0) for i, op in enumerate(second)] + ['<col class="c-label">']
    return "<colgroup>" + "".join(cols) + "</colgroup>"


def combined_table(data):
    """One table as in the article: registry labels left, operator labels right."""
    parents = [o for o in data["operators"] if o["side"] == "parent"]
    children = [o for o in data["operators"] if o["side"] == "child"]
    ops = parents + children
    first_child = children[0]["id"] if children else None

    # Every cell carries its side (s-parent/s-child), which sets its tint.
    edge = lambda op: f's-{op["side"]}' + (" edge" if op["id"] == first_child else "")
    # Sides on which a group has rows; the other half of its heading is greyed out.
    populated = {(r["group"], s) for r in data["rows"] for s in SIDES if r["group"] and r["labels"][s]}

    out = ['<table class="impl impl-combined">', colgroup(parents, children), "<thead>", "<tr>"]
    out.extend(side_headings(data, "parent", parents))
    out.extend(side_headings(data, "child", children, mirrored=True))
    out.append("</tr>\n<tr>")
    out.append('<td class="corner s-parent"></td>')
    # The row of names runs across the gap before a group, like the group
    # headings below. The group's heading above says what sets it apart, so
    # its operators need no detail line here.
    out.extend(operator_th(op, edge(op), with_detail=not op["group"]) for op in ops)
    out.append('<td class="corner s-child"></td>')
    out.append("</tr>\n</thead>\n<tbody>")
    for row in data["rows"]:
        if row["kind"] == "group":
            members = [r for r in data["rows"] if r["group"] == row["id"]]
            last = bool(members) and members[-1] is data["rows"][-1]
            out.append('<tr class="group">')
            for side, side_ops in (("parent", parents), ("child", children)):
                mirrored = side == "child"
                if (row["id"], side) in populated:
                    out.extend(group_cells(row, side, side_ops, mirrored))
                else:
                    out.append(group_block(row, side, len(side_ops) + 1, len(members) + 1, mirrored, last))
            out.append("</tr>")
            continue
        cls = "r-sub" if row["group"] else "r-top"
        out.append(f'<tr class="{cls}">')
        # A side on which the row's group has no rows is covered by group_block.
        if not row["group"] or (row["group"], "parent") in populated:
            out.append(label_cell(row, "parent", parents))
            out.extend(side_cells(row, "parent", parents))
        if not row["group"] or (row["group"], "child") in populated:
            out.extend(side_cells(row, "child", children, edge=True))
            out.append(label_cell(row, "child", children, "label-child "))
        out.append("</tr>")
    out.append("</tbody>\n</table>")
    return "\n".join(out)


def side_table(data, side):
    """A table for one side only, used on narrower screens."""
    ops = [o for o in data["operators"] if o["side"] == side]
    rows = data["rows"]
    # Skip group headings that have no rows on this side.
    populated = {r["group"] for r in rows if r["group"] and r["labels"][side]}

    out = [f'<table class="impl impl-side s-{side}">', colgroup(ops), "<thead>", "<tr>", '<td class="corner"></td>']
    # The row of names runs across the gap before a group of operators, like
    # the group headings below.
    out.extend(operator_th(op) for op in ops)
    out.append("</tr>\n</thead>\n<tbody>")
    for row in rows:
        if row["kind"] == "group":
            if row["id"] in populated:
                out.append('<tr class="group">' + "".join(group_cells(row, side, ops)) + "</tr>")
            continue
        if not row["labels"][side]:
            continue
        cls = "r-sub" if row["group"] else "r-top"
        out.append(f'<tr class="{cls}">')
        out.append(label_cell(row, side, ops))
        out.extend(side_cells(row, side, ops, layout="narrow"))
        out.append("</tr>")
    out.append("</tbody>\n</table>")
    return "\n".join(out)


def notes_html(data):
    if not data["notes"]:
        return ""
    # The table exists in two layouts, so each note links back to both; the
    # stylesheet shows the link for the layout on screen.
    back = "".join(
        f' <a class="back-ref back-{layout}" href="#ref-{layout}-{{n}}" aria-label="Back to the table">↩\ufe0e</a>'
        for layout in ("wide", "narrow")
    )
    items = "\n".join(
        f'<li id="note-{i}">{inline(text)}{back.format(n=i)}</li>' for i, text in enumerate(data["notes"], 1)
    )
    return f'<ol class="notes">\n{items}\n</ol>'


# --------------------------------------------------------------------------
# Pages


def fragment(name):
    """Read a content fragment; returns (html, updated date or None)."""
    text = (ROOT / "content" / name).read_text(encoding="utf-8")
    m = re.search(r"updated:\s*(\d{4})-(\d{2})-(\d{2})", text)
    updated = date(*map(int, m.groups())) if m else None
    return re.sub(r"<!--.*?-->\s*", "", text, count=1, flags=re.S), updated


def layout(*, title, description, canonical, base, body):
    """Shared page chrome. `base` is the relative path to the site root."""
    logo = (ROOT / "templates" / "logo.svg").read_text(encoding="utf-8").strip()
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(description)}">
  <meta name="color-scheme" content="light dark">
  <meta property="og:type" content="website">
  <meta property="og:title" content="{esc(title)}">
  <meta property="og:description" content="{esc(description)}">
  <meta property="og:url" content="{esc(canonical)}">
  <link rel="canonical" href="{esc(canonical)}">
  <link rel="icon" href="{base}favicon.svg" type="image/svg+xml">
  <link rel="stylesheet" href="{base}style.css">
</head>
<body>
  <div class="backdrop" aria-hidden="true"></div>

  <div class="top wrap">
    <a class="brand" href="{LABS_URL}" aria-label="deSEC Labs home">
      {logo}
      <span class="brand-name">deSEC <span class="brand-labs">Labs</span></span>
    </a>
    <nav aria-label="deSEC">
      <a href="https://desec.io/">desec.io</a>
      <a href="{REPO_URL}">GitHub</a>
    </nav>
  </div>

{body}

  <footer class="wrap">
    <p>© {date.today().year} <a href="https://desec.io/">deSEC e.V.</a></p>
    <p>
      <a href="{LABS_URL}">deSEC Labs</a>
      <a href="{REPO_URL}">GitHub</a>
      <a href="https://desec.io/impressum/">Imprint</a>
    </p>
  </footer>
</body>
</html>
"""


def image_page(data, table_only=False):
    """The table on its own, rendered to PNG: with title, notes and source
    line, or with `table_only` just the table and the date of the build."""
    title = "" if table_only else (
        '<p class="shot-title">DS automation: implementations at registries and DNS operators</p>'
    )
    below = f'<p class="shot-source">Generated on {long_date(date.today())}</p>' if table_only else (
        f'{notes_html(data)}\n    <p class="shot-source">As of {long_date(data["updated"])} · {SITE_URL}</p>'
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; base-uri 'none'; form-action 'none'">
  <title>DS Automation: implementations</title>
  <meta name="color-scheme" content="light">
  <link rel="stylesheet" href="style.css">
</head>
<body class="shot-page">
  <div class="shot">
    {title}
    <div class="scroll">
{combined_table(data)}
    </div>
    {below}
  </div>
</body>
</html>
"""


def side_detail(side):
    """A side's remark, for the heading over its one-sided table."""
    return f' <span class="detail">{esc(SIDE_DETAILS[side])}</span>' if side in SIDE_DETAILS else ""


def index_page(data):
    gtld, gtld_updated = fragment("gtld-status.html")
    asof = f'<p class="asof">As of {long_date(gtld_updated)}</p>' if gtld_updated else ""
    sides = "\n".join(
        f'<h3>{esc(title)}{side_detail(side)}</h3>\n<div class="scroll ops-{sum(o["side"] == side for o in data["operators"])}">\n{side_table(data, side)}\n</div>'
        for side, title in SIDES.items()
    )
    body = f"""  <header class="wrap hero">
    <a class="back" href="{LABS_URL}"><span aria-hidden="true">←</span> All projects</a>
    <h1>DS Automation</h1>
    <p class="lead">
      DNSSEC protects a domain only once its DS record is in the parent zone. With DS
      automation, the parent (a registry or registrar) picks that record up from signals the
      DNS operator publishes in the child zone, so enabling DNSSEC, rolling keys and changing
      operators need no manual steps. {rfc_link(10026)} (BCP&nbsp;246) describes how to operate it.
    </p>
    <p class="lead-more">
      This matters most when the signing algorithm has to change. Once an algorithm is no
      longer considered secure, every domain using it has to be signed with a new one and
      then needs a new DS record. Manual DS updates, one domain at a time, do not scale to
      that; with DS automation, the DNS operator can do them for all its zones at once.
      The coming transition to post-quantum algorithms will be such a change.
    </p>
    <nav class="jump" aria-label="On this page">
      <a href="#implementations">Implementations</a>
      <a href="#gtlds">Where gTLDs stand</a>
      <a href="#guides">Briefing and guides</a>
    </nav>
  </header>

  <main>
    <section id="implementations" class="wrap">
      <h2>Implementations</h2>
      <p>
        How registries and DNS operators have implemented DS automation.
        The details were confirmed with each operator.<br>
        Last reviewed on {long_date(data["updated"])}.
      </p>
    </section>

    <div class="impl-wide breakout">
      <div class="scroll">
{combined_table(data)}
      </div>
    </div>

    <div class="impl-narrow wrap">
{sides}
    </div>

    <section class="wrap">
      {notes_html(data)}
      <p class="contribute">
        Missing an implementation, or something out of date?
        <a href="{REPO_URL}/issues/new">Open an issue</a> or send a pull request against
        <a href="{REPO_URL}/blob/main/data/implementations.yaml"><code>data/implementations.yaml</code></a>.
        The table is also available <a href="implementations.json">as JSON</a>.
      </p>
    </section>

    <section class="wrap">
      {guide_cards()}
    </section>

    <section id="gtlds" class="wrap prose">
      <h2>Where gTLDs stand</h2>
      {asof}
      {gtld}
    </section>

    <section id="more" class="wrap prose">
      <h2>Background and contact</h2>
      <ul>
        <li>
          Our CircleID series on DNSSEC:
          <a href="https://circleid.com/posts/the-excruciating-slow-rise-of-dnssec">The Excruciating Slow Rise of DNSSEC</a>
          and
          <a href="https://circleid.com/posts/common-beliefs-about-dnssec-put-to-the-test-an-invitation-to-fact-check-your-assumptions">Common Beliefs About DNSSEC Put to the Test</a>.
        </li>
        <li>
          <a href="https://github.com/oskar456/cds-updates">cds-updates</a>: a community-maintained
          list of CDS/CDNSKEY support at registries, registrars and DNS providers, and of
          parent-side software.
        </li>
        <li>
          Running a registry and considering DS automation? We are happy to talk it through:
          <a href="mailto:{CONTACT}">{CONTACT}</a>.
        </li>
      </ul>
    </section>
  </main>"""
    return layout(
        title="DS Automation · deSEC Labs",
        description="How registries and DNS operators have implemented DS automation, with getting-started guides for both.",
        canonical=SITE_URL,
        base="",
        body=body,
    )


# Drawn for the briefing's card on the start page: the briefing as a small sheet.
BRIEFING_ART = '''<svg class="card-art" viewBox="0 0 180 250" aria-hidden="true" focusable="false">
  <rect class="art-sheet" x="1" y="1" width="178" height="248" rx="6"/>
  <rect class="art-ink" x="16" y="17" width="112" height="9" rx="2"/>
  <rect class="art-line" x="16" y="32" width="84" height="4" rx="2"/>
  <rect class="art-rule" x="16" y="44" width="148" height="1"/>
  <rect class="art-ink" x="16" y="54" width="54" height="5" rx="2"/>
  <rect class="art-card" x="16" y="65" width="148" height="22" rx="2"/>
  <rect class="art-amber" x="16" y="65" width="3" height="22"/>
  <rect class="art-ink" x="25" y="70" width="30" height="4" rx="2"/>
  <rect class="art-line" x="59" y="70" width="97" height="4" rx="2"/>
  <rect class="art-line" x="25" y="78" width="118" height="4" rx="2"/>
  <rect class="art-card" x="16" y="92" width="148" height="22" rx="2"/>
  <rect class="art-amber" x="16" y="92" width="3" height="22"/>
  <rect class="art-ink" x="25" y="97" width="26" height="4" rx="2"/>
  <rect class="art-line" x="55" y="97" width="101" height="4" rx="2"/>
  <rect class="art-line" x="25" y="105" width="104" height="4" rx="2"/>
  <rect class="art-card" x="16" y="119" width="148" height="22" rx="2"/>
  <rect class="art-amber" x="16" y="119" width="3" height="22"/>
  <rect class="art-ink" x="25" y="124" width="28" height="4" rx="2"/>
  <rect class="art-line" x="57" y="124" width="99" height="4" rx="2"/>
  <rect class="art-line" x="25" y="132" width="126" height="4" rx="2"/>
  <rect class="art-card" x="16" y="146" width="148" height="22" rx="2"/>
  <rect class="art-amber" x="16" y="146" width="3" height="22"/>
  <rect class="art-ink" x="25" y="151" width="36" height="4" rx="2"/>
  <rect class="art-line" x="65" y="151" width="91" height="4" rx="2"/>
  <rect class="art-line" x="25" y="159" width="112" height="4" rx="2"/>
  <rect class="art-ink" x="16" y="177" width="62" height="5" rx="2"/>
  <rect class="art-line" x="16" y="188" width="148" height="4" rx="2"/>
  <rect class="art-line" x="16" y="196" width="104" height="4" rx="2"/>
  <rect class="art-callout" x="16" y="207" width="148" height="18" rx="3"/>
  <rect class="art-parent" x="16.5" y="231.5" width="70" height="12" rx="3"/>
  <rect class="art-child" x="93.5" y="231.5" width="70" height="12" rx="3"/>
</svg>'''


def guide_cards():
    """Links to the guides, for the start page."""
    cards = "\n".join(
        f'''        <a class="guide-card{" featured" if g.get("featured") else ""}" href="{g["slug"]}/">
          <span class="kind">{g["kind"]}</span>
          <span class="guide-title">{g["card_title"]}</span>
          <span class="guide-text">{g["card_text"]}</span>
          <span class="guide-more">Read the {g["noun"]} <span aria-hidden="true">→</span></span>
          {BRIEFING_ART if g.get("featured") else ""}
        </a>'''
        for g in GUIDES
    )
    return f'''<div class="guide-cards" id="guides">
{cards}
      </div>'''


def guide_page(guide, with_pdf):
    content, updated = fragment(guide["slug"] + ".html")
    content = content.replace(
        "{{contact}}",
        f'<a href="mailto:{CONTACT}">get in touch</a><span class="print-inline"> ({CONTACT})</span>',
    ).replace("{{table}}", '<a href="../#implementations">implementations table</a>')
    meta = f"Last updated on {long_date(updated)}" if updated else ""
    if with_pdf:
        sep = " · " if meta else ""
        meta += f'<span class="no-print">{sep}<a href="{guide["pdf"]}">Download as PDF</a></span>'
    url = f'{SITE_URL}{guide["slug"]}/'
    in_footer = bool(guide.get("date_in_footer") and updated)
    if in_footer:
        footer = f'Updated {long_date(updated)} · <a href="{url}">{url}</a>'
    else:
        footer = f'This {guide["noun"]} lives at <a href="{url}">{url}</a>'
    body = f"""  <header class="wrap hero">
    <a class="back" href="../"><span aria-hidden="true">←</span> DS Automation</a>
    <h1>{guide["title"]}</h1>
    <p class="lead">{guide["lead"]}</p>
    <p class="meta{" no-print" if in_footer else ""}">{meta}</p>
  </header>

  <main class="wrap prose guide guide-{guide["slug"]}">
{content}
  </main>

  <p class="print-footer">
    © {date.today().year} deSEC e.V. · {footer}
  </p>"""
    return layout(
        title=f'{guide["title"]} · deSEC Labs',
        description=guide["description"],
        canonical=url,
        base="../",
        body=body,
    )


def pdf_source(page_html):
    """The page as printed to PDF. A relative link would end up in the PDF as a
    file: path on the build machine, so links into the site are made absolute."""
    return re.sub(r'(<a\b[^>]*?\bhref=")\.\./', lambda m: m.group(1) + SITE_URL, page_html)


def print_pdf(browser, page, target, no_sandbox):
    cmd = [browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer"]
    if no_sandbox:
        cmd.append("--no-sandbox")
    cmd += [f"--print-to-pdf={target}", page.as_uri()]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    if not target.is_file() or target.stat().st_size < 1000:
        sys.exit(f"PDF was not written to {target}")


def render_png(browser, page, target, no_sandbox):
    """Screenshot `page` at twice the CSS resolution and trim the empty space
    around the content, leaving a margin."""
    from PIL import Image, ImageChops

    scale, width, height, margin = 2, 2400, 2600, 24
    cmd = [browser, "--headless=new", "--disable-gpu", "--hide-scrollbars",
           f"--force-device-scale-factor={scale}", f"--window-size={width},{height}"]
    if no_sandbox:
        cmd.append("--no-sandbox")
    cmd += [f"--screenshot={target}", page.as_uri()]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    if not target.is_file():
        sys.exit(f"PNG was not written to {target}")
    image = Image.open(target).convert("RGB")
    blank = Image.new("RGB", image.size, image.getpixel((0, 0)))
    box = ImageChops.difference(image, blank).getbbox()
    if not box:
        sys.exit("PNG of the table is empty")
    if box[3] >= image.height - 1:
        sys.exit("table is taller than the screenshot window; raise the height in render_png")
    if box[2] >= image.width - 1:
        sys.exit("table is wider than the screenshot window; raise the width in render_png")
    pad = margin * scale
    box = (max(box[0] - pad, 0), max(box[1] - pad, 0), min(box[2] + pad, image.width), min(box[3] + pad, image.height))
    image.crop(box).save(target, optimize=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pdf-browser", help="Chrome/Chromium binary used to print the guide to PDF and render the table as PNG")
    parser.add_argument("--pdf-no-sandbox", action="store_true", help="pass --no-sandbox to the browser (CI)")
    args = parser.parse_args()

    data = load_data(ROOT / "data" / "implementations.yaml")

    if SITE.exists():
        shutil.rmtree(SITE)
    shutil.copytree(ROOT / "static", SITE)
    (SITE / ".nojekyll").touch()

    (SITE / "index.html").write_text(index_page(data), encoding="utf-8")
    (SITE / "implementations.json").write_text(export_json(data) + "\n", encoding="utf-8")
    for guide in GUIDES:
        page = SITE / guide["slug"] / "index.html"
        page.parent.mkdir()
        page_html = guide_page(guide, with_pdf=bool(args.pdf_browser))
        page.write_text(page_html, encoding="utf-8")
        if args.pdf_browser:
            source = page.parent / "print.html"
            source.write_text(pdf_source(page_html), encoding="utf-8")
            print_pdf(args.pdf_browser, source, page.parent / guide["pdf"], args.pdf_no_sandbox)
            source.unlink()
    if args.pdf_browser:
        shot = SITE / "table-image.html"
        for name, table_only in ((PNG_NAME, False), (PNG_TABLE_ONLY_NAME, True)):
            shot.write_text(image_page(data, table_only), encoding="utf-8")
            render_png(args.pdf_browser, shot, SITE / name, args.pdf_no_sandbox)
        shot.unlink()

    ops = data["operators"]
    print(f"built {SITE.relative_to(ROOT)}/: {len(ops)} operators, "
          f"{sum(r['kind'] != 'group' for r in data['rows'])} rows, {len(data['notes'])} notes"
          + (", PDF, PNG" if args.pdf_browser else ""))


if __name__ == "__main__":
    main()
