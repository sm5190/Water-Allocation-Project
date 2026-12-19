"""Synthetic, fictional fixtures. They make no claim about any real law.

All URLs use the reserved example.invalid domain. Run as a script to write a
demonstration input set::

    uv run python tests/synthetic.py OUTPUT_DIR
"""

from __future__ import annotations

import csv
import io
import sys
from collections.abc import Sequence
from pathlib import Path

from water_alloc.contracts.model import CONTRACT, Kind

RR = CONTRACT.headers(Kind.RULE_REGISTER)
SL = CONTRACT.headers(Kind.SEARCH_LOG)
HL = CONTRACT.headers(Kind.HISTORICAL_SOURCE_LOG)

EVIDENCE = {
    "Spanish": "Durante la situación de alerta, la dotación de riego se reducirá un 20 %.",
    "Arabic": "في حالة الإنذار، تخفض حصص الري بنسبة 20%.",
    "Hebrew": "במצב התראה יופחתו הקצאות ההשקיה ב-20%.",
    "Chinese": "在预警状态下，灌溉配水量减少20%。",
}


def rule_row(**overrides: str) -> dict[str, str]:
    row = {
        "Rule ID": "1",
        "Provision ID": "Spain_DemoPlan_P01",
        "Student Initials": "QA",
        "Entry Date": "2026-12-19",
        "Country": "Spain",
        "Jurisdiction Level": "Basin/Sub-basin",
        "Area Name": "Demo River Basin (synthetic)",
        "Water Source": "Surface Water",
        "Source Document": "Demo Drought Plan (synthetic fixture)",
        "Document Year": "2026",
        "Rule Force / Status": "Mandatory wording",
        "Affected User / Use": "irrigation users",
        "Plain-Language Rule Description": "During Alert, irrigation allocation is reduced by 20%.",
        "Allocative Action": "reduce allocation",
        "Allocative Value": "20%",
        "Condition / Trigger": "Drought stage = Alert",
        "Periodicity": "Temporary/Event-specific",
        "Exact Original-Language Evidence": EVIDENCE["Spanish"],
        "Source File": "Spain_DemoAuthority_DemoDroughtPlan_2026.pdf",
        "Source Location": "Article 8 | PDF p. 12",
        "Source URL": "https://example.invalid/demo-plan.pdf",
        "Translation Status": "AI-assisted translation",
        "Review Flag": "Clear",
    }
    _apply(row, overrides, RR)
    return row


def search_row(**overrides: str) -> dict[str, str]:
    row = {
        "Country": "Spain",
        "Assigned Jurisdiction": "National/Whole country",
        "Student": "QA",
        "AI Discovery Date": "2026-09-01",
        "AI Product / Platform": "Demo Assistant",
        "Exact AI Model": "Not shown",
        "Prompt Version": "v1",
        "Final Discovery Chat Link": "https://example.invalid/chat/demo",
        "Chat Link Last Updated": "2026-09-03",
        "AQUALEX/FAOLEX Cross-Check": "Yes",
        "Final AI Gap-Check Completed": "Yes",
        "Approximate Search Time (hours)": "5.5",
        "Important Unresolved Source Issue": "No",
        "Unresolved Source Issue Type": "None",
        "Unresolved Source Issue Notes": "None",
        "Country Search Status": "Collection Complete",
    }
    _apply(row, overrides, SL)
    return row


def historical_row(**overrides: str) -> dict[str, str]:
    row = {
        "Country": "Spain",
        "Exact Document Title": "Decreto de sequía de demostración (synthetic fixture)",
        "Issuing Authority": "Demo Basin Authority",
        "Document Year": "1995",
        "Historical Status": "Expired",
        "Operative From": "1995",
        "Operative To": "Not stated",
        "Brief Allocation-Relevant Description": (
            "Fictional drought decree allowing temporary reductions in irrigation."
        ),
        "Source File": "Spain_DemoAuthority_DemoDroughtDecree_1995.pdf",
        "Source URL": "https://example.invalid/demo-decree.pdf",
        "Operative-Period Evidence / Notes": "Fixture: expiry clause on PDF p. 3.",
    }
    _apply(row, overrides, HL)
    return row


def _apply(row: dict[str, str], overrides: dict[str, str], header: Sequence[str]) -> None:
    for key, value in overrides.items():
        if key not in header:
            raise KeyError(key)
        row[key] = value


def csv_bytes(
    header: Sequence[str],
    rows: Sequence[Sequence[str]],
    encoding: str = "utf-8",
    bom: bool = False,
    newline: str = "\r\n",
) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator=newline)
    writer.writerow(header)
    writer.writerows(rows)
    data = buffer.getvalue().encode(encoding)
    return (b"\xef\xbb\xbf" + data) if bom else data


def dict_rows(header: Sequence[str], rows: Sequence[dict[str, str]]) -> list[list[str]]:
    return [[row.get(name, "") for name in header] for row in rows]


def rules_csv(rows: Sequence[dict[str, str]], encoding: str = "utf-8", bom: bool = False) -> bytes:
    return csv_bytes(RR, dict_rows(RR, rows), encoding=encoding, bom=bom)


def sibling_rows(count: int = 682) -> list[dict[str, str]]:
    """Many outcomes under one provision (the legacy dataset has a 682-row provision)."""
    return [
        rule_row(
            **{
                "Rule ID": str(1000 + i),
                "Provision ID": "Demo_WaterRules_P44",
                "Affected User / Use": f"allocation holder group {i:03d} (synthetic)",
                "Allocative Value": f"{i + 1} m³/year",
            }
        )
        for i in range(count)
    ]


def write_demo_inputs(directory: Path) -> dict[str, Path]:
    """A small demonstration set exercising the main legacy issues."""
    directory.mkdir(parents=True, exist_ok=True)
    multiline = 'Artículo 8.\r\n"1. Durante la alerta" se reducirá un 20 %.\nLínea final.'
    register_a = [
        rule_row(**{"Rule ID": "1"}),
        rule_row(
            **{
                "Rule ID": "2",
                "Exact Original-Language Evidence": EVIDENCE["Arabic"],
                "Country": "Jordan",
                "Source File": "Jordan_Demo_Rules_2026.pdf",
            }
        ),
        rule_row(
            **{
                "Rule ID": "3",
                "Exact Original-Language Evidence": EVIDENCE["Hebrew"],
                "Country": "Israel",
                "Source File": "Israel_Demo_Rules_2026.pdf",
            }
        ),
        rule_row(
            **{
                "Rule ID": "4",
                "Exact Original-Language Evidence": EVIDENCE["Chinese"],
                "Country": "China",
                "Source File": "China_Demo_Rules_2026.pdf",
            }
        ),
        rule_row(**{"Rule ID": "5", "Exact Original-Language Evidence": multiline}),
        rule_row(**{"Rule ID": "5", "Entry Date": "03/04/2026"}),  # duplicate + ambiguous
        rule_row(**{"Rule ID": "6", "Allocative Value": "=SUM(A1:A2)"}),  # formula-like
        rule_row(**{"Rule ID": "7", "Source Location": "Article 9"}),  # missing PDF page
        rule_row(
            **{
                "Rule ID": "8",
                "Allocative Action": "prioritize",
                "Allocative Value": "Not stated",
                "Exact Original-Language Evidence": (
                    "El abastecimiento a la población tendrá prioridad."
                ),
            }
        ),
        rule_row(**{"Rule ID": "9", "Periodicity": "Other"}),  # invalid vocabulary
    ]
    rows_a = dict_rows(RR, register_a)
    rows_a.insert(3, [""] * len(RR))  # empty padding inside the data
    rows_a.append(["10", "", "", "", "Spain"] + [""] * (len(RR) - 5))  # partial record
    rows_a.extend([[""] * len(RR)] * 3)  # trailing padding
    paths = {
        "register_a": directory / "demo_register_a_utf8_bom.csv",
        "register_b": directory / "demo_register_b_cp1252.csv",
        "search_log": directory / "demo_search_log.csv",
        "historical": directory / "demo_historical_log.csv",
    }
    paths["register_a"].write_bytes(csv_bytes(RR, rows_a, bom=True))

    register_b = [
        rule_row(
            **{
                "Rule ID": "5",
                "Provision ID": "Spain_DemoLey_P01",
                "Allocative Value": "7.000 metros cúbicos",
                "Exact Original-Language Evidence": (
                    "La extracción no podrá superar 7.000 metros cúbicos al año."
                ),
            }
        ),
        rule_row(**{"Rule ID": "11", "Entry Date": "2026/12/19"}),  # non-ISO
        rule_row(**{"Rule ID": "12", "Rule Force / Status": "mandatory wording"}),  # variant
    ]
    paths["register_b"].write_bytes(rules_csv(register_b, encoding="cp1252"))

    search = [
        search_row(),
        search_row(
            **{
                "Country": "Libya",
                "Country Search Status": "Discovery Complete",
                "Exact AI Model": "",
                "Final Discovery Chat Link": "",
            }
        ),
        search_row(
            **{
                "Country": "Greece",
                "Country Search Status": "",
                "AI Discovery Date": "",
                "Approximate Search Time (hours)": "",
            }
        ),
    ]
    paths["search_log"].write_bytes(csv_bytes(SL, dict_rows(SL, search)))
    paths["historical"].write_bytes(csv_bytes(HL, dict_rows(HL, [historical_row()])))
    return paths


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1:
        print("usage: python tests/synthetic.py OUTPUT_DIR", file=sys.stderr)
        return 2
    for name, path in write_demo_inputs(Path(argv[0])).items():
        print(f"{name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
