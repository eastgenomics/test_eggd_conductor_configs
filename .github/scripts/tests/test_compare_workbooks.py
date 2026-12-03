import openpyxl
import pytest

import compare_workbooks as c

HEADER = ["CSQ_SYMBOL", "CHROM", "POS", "REF", "ALT", "Transcript", "VAF"]
ROW_A = ["BRAF", "7", 140753336, "A", "T", "NM_004333.6", 0.31]
ROW_B = ["TP53", "17", 7675088, "C", "T", "NM_000546.6", 0.45]


def make_workbook(path, sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    wb.save(path)
    return path


@pytest.fixture
def ref(tmp_path):
    return make_workbook(tmp_path / "ref.xlsx", {
        "summary": [["Sample", "X-123"], ["Run", "run1"]],
        "variants": [HEADER, ROW_A, ROW_B],
    })


def compare(tmp_path, ref, sheets, **kwargs):
    new = make_workbook(tmp_path / "new.xlsx", sheets)
    return c.compare_workbooks(ref, new, **kwargs)


SUMMARY = [["Sample", "X-123"], ["Run", "run1"]]


def test_identical(tmp_path, ref):
    result = compare(tmp_path, ref, {"summary": SUMMARY, "variants": [HEADER, ROW_A, ROW_B]})
    assert not result["has_diff"]


def test_row_order_ignored_on_variant_sheet(tmp_path, ref):
    result = compare(tmp_path, ref, {"summary": SUMMARY, "variants": [HEADER, ROW_B, ROW_A]})
    assert not result["has_diff"]


def test_row_removed_and_added(tmp_path, ref):
    row_c = ["KRAS", "12", 25245350, "C", "A", "NM_004985.5", 0.2]
    result = compare(tmp_path, ref, {"summary": SUMMARY, "variants": [HEADER, ROW_A, row_c]})
    sheet = result["sheets"]["variants"]
    assert sheet["rows_removed"] == [("17", "7675088", "C", "T", "NM_000546.6")]
    assert sheet["rows_added"] == [("12", "25245350", "C", "A", "NM_004985.5")]
    assert result["has_diff"]


def test_value_changed(tmp_path, ref):
    changed = ROW_A[:-1] + [0.32]
    result = compare(tmp_path, ref, {"summary": SUMMARY, "variants": [HEADER, changed, ROW_B]})
    assert result["sheets"]["variants"]["changed"] == [
        (("7", "140753336", "A", "T", "NM_004333.6"), "VAF", 0.31, 0.32)
    ]


def test_column_added_and_reordered(tmp_path, ref):
    header = ["CHROM", "CSQ_SYMBOL", "POS", "REF", "ALT", "Transcript", "VAF", "DP"]
    rows = [[r[1], r[0], *r[2:], 500] for r in (ROW_A, ROW_B)]
    sheet = compare(tmp_path, ref, {"summary": SUMMARY, "variants": [header, *rows]})["sheets"]["variants"]
    assert sheet["columns_added"] == ["DP"]
    assert sheet["column_order_changed"]
    assert not sheet["changed"]


def test_same_variant_on_two_transcripts_kept_separate(tmp_path):
    other_tx = ROW_A[:5] + ["NM_001374258.1", 0.31]
    ref = make_workbook(tmp_path / "ref.xlsx", {"variants": [HEADER, ROW_A, other_tx]})
    result = compare(tmp_path, ref, {"variants": [HEADER, ROW_A]})
    assert result["sheets"]["variants"]["rows_removed"] == [
        ("7", "140753336", "A", "T", "NM_001374258.1")
    ]


def test_duplicate_rows_counted(tmp_path):
    ref = make_workbook(tmp_path / "ref.xlsx", {"variants": [HEADER, ROW_A, ROW_A]})
    result = compare(tmp_path, ref, {"variants": [HEADER, ROW_A]})
    assert len(result["sheets"]["variants"]["rows_removed"]) == 1


def test_non_variant_sheet_compared_by_cell(tmp_path, ref):
    summary = [["Sample", "X-123"], ["Run", "run2"]]
    result = compare(tmp_path, ref, {"summary": summary, "variants": [HEADER, ROW_A, ROW_B]})
    assert result["sheets"]["summary"]["changed"] == [("B2", "run1", "run2")]


def test_sheets_added_and_removed(tmp_path, ref):
    result = compare(tmp_path, ref, {"variants": [HEADER, ROW_A, ROW_B], "msi_tmb": [["MSI", 1]]})
    assert result["sheets_removed"] == ["summary"]
    assert result["sheets_added"] == ["msi_tmb"]
    assert result["has_diff"]


def test_ignore_sheet(tmp_path, ref):
    summary = [["Sample", "X-123"], ["Run", "run2"]]
    result = compare(
        tmp_path, ref, {"summary": summary, "variants": [HEADER, ROW_A, ROW_B]},
        ignore_sheets=["summary"],
    )
    assert not result["has_diff"]


def test_report_lists_differences(tmp_path, ref):
    changed = ROW_A[:-1] + [0.32]
    result = compare(tmp_path, ref, {"summary": SUMMARY, "variants": [HEADER, changed, ROW_B]})
    report = c.render_report(result, "ref.xlsx", "new.xlsx")
    assert "Differences found" in report
    assert "| 7:140753336:A:T:NM_004333.6 | VAF | 0.31 | 0.32 |" in report


def test_summary_has_counts_but_no_variant_details(tmp_path, ref):
    changed = ROW_A[:-1] + [0.32]
    result = compare(tmp_path, ref, {"summary": SUMMARY, "variants": [HEADER, changed]})
    summary = c.render_summary(result, "ref.xlsx", "new.xlsx")
    assert "| variants | rows 2 → 1; 0 added, 1 removed, 1 cell changes" in summary
    assert "140753336" not in summary
    assert "7675088" not in summary


def test_summary_no_diff(tmp_path, ref):
    result = compare(tmp_path, ref, {"summary": SUMMARY, "variants": [HEADER, ROW_A, ROW_B]})
    assert "No differences found" in c.render_summary(result, "a", "b")


@pytest.fixture
def many_removed(tmp_path):
    rows = [["G", "1", i, "A", "T", "NM_1", 0.1] for i in range(60)]
    ref = make_workbook(tmp_path / "ref.xlsx", {"variants": [HEADER, *rows]})
    return compare(tmp_path, ref, {"variants": [HEADER]})


def test_report_lists_everything_by_default(many_removed):
    report = c.render_report(many_removed, "a", "b")
    assert report.count("- `1:") == 60
    assert "more" not in report


def test_report_truncates_with_limit(many_removed):
    report = c.render_report(many_removed, "a", "b", limit=50)
    assert report.count("- `1:") == 50
    assert "and 10 more" in report


@pytest.mark.parametrize("fail_flag, expected", [([], 0), (["--fail-on-diff"], 1)])
def test_main_exit_code(tmp_path, ref, monkeypatch, fail_flag, expected):
    new = make_workbook(tmp_path / "new.xlsx", {"summary": SUMMARY, "variants": [HEADER, ROW_A]})
    report = tmp_path / "report.md"
    summary = tmp_path / "summary.md"
    monkeypatch.setattr("sys.argv", [
        "x", str(ref), str(new), "--report", str(report), "--summary", str(summary), *fail_flag
    ])
    assert c.main() == expected
    assert "7675088" in report.read_text()
    assert "Differences found" in summary.read_text()
    assert "7675088" not in summary.read_text()


def test_main_no_diff_passes_with_fail_flag(tmp_path, ref, monkeypatch):
    report = tmp_path / "report.md"
    monkeypatch.setattr("sys.argv", ["x", str(ref), str(ref), "--report", str(report), "--fail-on-diff"])
    assert c.main() == 0
    assert "No differences found" in report.read_text()
