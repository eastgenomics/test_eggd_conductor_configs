#!/usr/bin/env python3
"""
Compare a newly generated variant workbook against a reference workbook
and write a markdown report of the differences.

Variant sheets (header row containing CHROM, POS, REF and ALT) are
compared by variant, so a row moving position isn't reported as a
change. Each row is keyed on CHROM/POS/REF/ALT, plus the transcript
column if there is one. All other sheets (e.g. the summary sheet) are
compared cell by cell.

Usage:
    compare_workbooks.py reference.xlsx new.xlsx --report report.md
        [--summary summary.md] [--max-details N]
        [--ignore-sheet NAME ...] [--fail-on-diff]

The report lists every difference (or the first N of each kind with
--max-details); the summary only gives the overall result and the
counts per sheet.

Exit codes: 0 = no differences (or differences without --fail-on-diff),
1 = differences found with --fail-on-diff
"""
import argparse
from collections import Counter
from pathlib import Path

import openpyxl

VARIANT_KEY_COLUMNS = ["CHROM", "POS", "REF", "ALT"]
TRANSCRIPT_COLUMNS = ["Transcript", "CSQ_Feature"]


def read_sheet(sheet):
    """Return all rows of a sheet as lists of values, trailing blanks removed"""
    rows = []
    for row in sheet.iter_rows(values_only=True):
        values = list(row)
        while values and values[-1] in (None, ""):
            values.pop()
        rows.append(values)
    while rows and not rows[-1]:
        rows.pop()
    return rows


def is_variant_sheet(rows):
    return bool(rows) and all(c in rows[0] for c in VARIANT_KEY_COLUMNS)


def fmt(value):
    text = "" if value is None else str(value)
    text = text.replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= 80 else text[:77] + "..."


def keyed_rows(rows):
    """
    Map each data row to a unique key of the variant columns (+ transcript),
    numbering repeats so duplicate keys are kept rather than overwritten
    """
    header = [str(h) if h is not None else "" for h in rows[0]]
    key_cols = VARIANT_KEY_COLUMNS + [c for c in TRANSCRIPT_COLUMNS if c in header][:1]
    idx = [header.index(c) for c in key_cols]

    seen = Counter()
    keyed = {}
    for row in rows[1:]:
        row = row + [None] * (len(header) - len(row))
        base = tuple(fmt(row[i]) for i in idx)
        seen[base] += 1
        key = base if seen[base] == 1 else base + (f"#{seen[base]}",)
        keyed[key] = dict(zip(header, row))

    return header, key_cols, keyed


def compare_variant_sheet(ref_rows, new_rows):
    ref_header, key_cols, ref = keyed_rows(ref_rows)
    new_header, _, new = keyed_rows(new_rows)

    result = {
        "columns_removed": [c for c in ref_header if c not in new_header],
        "columns_added": [c for c in new_header if c not in ref_header],
        "column_order_changed": (
            [c for c in ref_header if c in new_header]
            != [c for c in new_header if c in ref_header]
        ),
        "rows_removed": [k for k in ref if k not in new],
        "rows_added": [k for k in new if k not in ref],
        "changed": [],
        "key_cols": key_cols,
        "ref_rows": len(ref),
        "new_rows": len(new),
    }

    shared_cols = [c for c in ref_header if c in new_header]
    for key in ref:
        if key in new:
            for col in shared_cols:
                if ref[key].get(col) != new[key].get(col):
                    result["changed"].append(
                        (key, col, ref[key].get(col), new[key].get(col))
                    )

    result["has_diff"] = any([
        result["columns_removed"], result["columns_added"],
        result["column_order_changed"], result["rows_removed"],
        result["rows_added"], result["changed"],
    ])
    return result


def compare_cells(ref_rows, new_rows):
    changed = []
    for r in range(max(len(ref_rows), len(new_rows))):
        ref_row = ref_rows[r] if r < len(ref_rows) else []
        new_row = new_rows[r] if r < len(new_rows) else []
        for c in range(max(len(ref_row), len(new_row))):
            ref_val = ref_row[c] if c < len(ref_row) else None
            new_val = new_row[c] if c < len(new_row) else None
            if ref_val != new_val:
                cell = f"{openpyxl.utils.get_column_letter(c + 1)}{r + 1}"
                changed.append((cell, ref_val, new_val))
    return {"changed": changed, "has_diff": bool(changed)}


def compare_workbooks(ref_path, new_path, ignore_sheets=()):
    ref_wb = openpyxl.load_workbook(ref_path, read_only=True, data_only=True)
    new_wb = openpyxl.load_workbook(new_path, read_only=True, data_only=True)

    ref_names = [s for s in ref_wb.sheetnames if s not in ignore_sheets]
    new_names = [s for s in new_wb.sheetnames if s not in ignore_sheets]

    results = {
        "sheets_removed": [s for s in ref_names if s not in new_names],
        "sheets_added": [s for s in new_names if s not in ref_names],
        "sheets": {},
    }

    for name in ref_names:
        if name not in new_names:
            continue
        ref_rows = read_sheet(ref_wb[name])
        new_rows = read_sheet(new_wb[name])
        if is_variant_sheet(ref_rows) and is_variant_sheet(new_rows):
            results["sheets"][name] = {"type": "variant", **compare_variant_sheet(ref_rows, new_rows)}
        else:
            results["sheets"][name] = {"type": "cells", **compare_cells(ref_rows, new_rows)}

    results["has_diff"] = bool(
        results["sheets_removed"] or results["sheets_added"]
        or any(s["has_diff"] for s in results["sheets"].values())
    )
    return results


def limited(items, limit):
    if limit is None:
        return items, 0
    return items[:limit], max(0, len(items) - limit)


def sheet_result_text(res):
    if not res["has_diff"]:
        return "no differences"
    if res["type"] == "cells":
        return f"{len(res['changed'])} cells differ"
    return (
        f"rows {res['ref_rows']} → {res['new_rows']}; "
        f"{len(res['rows_added'])} added, {len(res['rows_removed'])} removed, "
        f"{len(res['changed'])} cell changes; "
        f"{len(res['columns_added'])} columns added, "
        f"{len(res['columns_removed'])} removed"
        + ("; column order changed" if res["column_order_changed"] else "")
    )


def render_summary(results, ref_name, new_name):
    """Overview of the comparison: overall result and counts per sheet"""
    out = [f"## Workbook comparison\n\nReference: `{ref_name}`  \nNew: `{new_name}`\n"]

    if not results["has_diff"]:
        out.append("✅ **No differences found**\n")
        return "\n".join(out)

    out.append("⚠️ **Differences found**\n")

    if results["sheets_removed"]:
        out.append(f"- Sheets removed: `{'`, `'.join(results['sheets_removed'])}`")
    if results["sheets_added"]:
        out.append(f"- Sheets added: `{'`, `'.join(results['sheets_added'])}`")

    out.append("\n| Sheet | Result |\n|---|---|")
    for name, res in results["sheets"].items():
        out.append(f"| {fmt(name)} | {sheet_result_text(res)} |")

    return "\n".join(out) + "\n"


def render_report(results, ref_name, new_name, limit=None):
    """
    Full report: the summary followed by every difference on each sheet,
    or the first `limit` of each kind of difference if a limit is given
    """
    out = [render_summary(results, ref_name, new_name)]

    for name, res in results["sheets"].items():
        if not res["has_diff"]:
            continue
        out.append(f"\n### {name}\n")

        if res["type"] == "cells":
            rows, more = limited(res["changed"], limit)
            out.append("| Cell | Reference | New |\n|---|---|---|")
            out += [f"| {c} | {fmt(a)} | {fmt(b)} |" for c, a, b in rows]
            if more:
                out.append(f"\n…and {more} more")
            continue

        if res["columns_removed"]:
            out.append(f"Columns removed: `{'`, `'.join(map(str, res['columns_removed']))}`\n")
        if res["columns_added"]:
            out.append(f"Columns added: `{'`, `'.join(map(str, res['columns_added']))}`\n")
        if res["column_order_changed"]:
            out.append("Column order changed\n")

        key_label = "/".join(res["key_cols"])
        for label, keys in (("Rows removed", res["rows_removed"]), ("Rows added", res["rows_added"])):
            if keys:
                rows, more = limited(keys, limit)
                out.append(f"**{label}** ({key_label}):\n")
                out += [f"- `{':'.join(k)}`" for k in rows]
                if more:
                    out.append(f"- …and {more} more")
                out.append("")

        if res["changed"]:
            rows, more = limited(res["changed"], limit)
            out.append(f"**Changed values**\n\n| Variant ({key_label}) | Column | Reference | New |\n|---|---|---|---|")
            out += [f"| {':'.join(k)} | {fmt(c)} | {fmt(a)} | {fmt(b)} |" for k, c, a, b in rows]
            if more:
                out.append(f"\n…and {more} more")

    return "\n".join(out) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("reference", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--report", type=Path, required=True, help="full report (markdown)")
    parser.add_argument("--summary", type=Path, help="summary with counts per sheet (markdown)")
    parser.add_argument("--max-details", type=int, help="limit each list of differences in the report")
    parser.add_argument("--ignore-sheet", action="append", default=[])
    parser.add_argument("--fail-on-diff", action="store_true")
    args = parser.parse_args()

    results = compare_workbooks(args.reference, args.new, args.ignore_sheet)
    report = render_report(results, args.reference.name, args.new.name, args.max_details)
    args.report.write_text(report)
    if args.summary:
        args.summary.write_text(render_summary(results, args.reference.name, args.new.name))
    print(report)

    return 1 if results["has_diff"] and args.fail_on_diff else 0


if __name__ == "__main__":
    raise SystemExit(main())
