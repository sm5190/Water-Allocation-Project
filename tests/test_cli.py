"""End-to-end CLI behaviour and exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from water_alloc.cli import main

from conftest import KIT
from synthetic import rule_row, rules_csv, write_demo_inputs


def run(capsys: pytest.CaptureFixture[bytes], *argv: str) -> tuple[int, dict[str, object]]:
    code = main(list(argv))
    captured = capsys.readouterr()
    text = captured.out.decode("utf-8")
    return code, json.loads(text) if text.strip() else {}


def test_import_export_reconcile_via_cli(
    tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    paths = write_demo_inputs(tmp_path / "in")
    base = [
        "import",
        "--input", "rule_register", "Register A", str(paths["register_a"]),
        "--input", "rule_register", "Register B", str(paths["register_b"]),
        "--encoding", "Register B", "cp1252",
        "--input", "search_log", "Search Log", str(paths["search_log"]),
        "--input", "historical_source_log", "Historical Log", str(paths["historical"]),
    ]  # fmt: skip
    code, result = run(capsysbinary, *base, "--out", str(tmp_path / "out"))
    assert code == 0 and result["status"] == "written"
    code, result = run(capsysbinary, *base, "--out", str(tmp_path / "out"))
    assert code == 0 and result["status"] == "identical_rerun"

    code, result = run(
        capsysbinary, "export", "--staging", str(tmp_path / "out"), "--kind", "rule_register",
        "--out", str(tmp_path / "exp" / "rules.csv"),
    )  # fmt: skip
    assert code == 1 and "strict validation" in str(result["error"])
    assert not (tmp_path / "exp" / "rules.csv").exists()
    code, result = run(
        capsysbinary, "export", "--staging", str(tmp_path / "out"), "--kind", "rule_register",
        "--sheet", "Register A", "--legacy-snapshot", "--out", str(tmp_path / "exp" / "rules.csv"),
    )  # fmt: skip
    assert code == 0
    assert (tmp_path / "exp" / "rules.csv.report.json").is_file()

    code, result = run(
        capsysbinary, "export", "--staging", str(tmp_path / "out"), "--kind", "rule_register",
        "--sheet", "Historical Log", "--out", str(tmp_path / "exp" / "bad.csv"),
    )  # fmt: skip
    assert code == 2

    code, result = run(
        capsysbinary, "reconcile", "--old", str(tmp_path / "out"), "--new", str(tmp_path / "out"),
        "--out", str(tmp_path / "rec.json"),
    )  # fmt: skip
    assert code == 0
    summary = result["summary"]
    assert isinstance(summary, dict) and set(summary) == {"unchanged"}


def test_validate_strict(tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]) -> None:
    code, result = run(
        capsysbinary, "validate", "--kind", "rule_register", str(KIT / "SyntheticRules.csv")
    )
    assert code == 0 and result["valid"] is True
    bad = tmp_path / "bad.csv"
    bad.write_bytes(rules_csv([rule_row(**{"Entry Date": "19/12/2026"})]))
    code, result = run(capsysbinary, "validate", "--kind", "rule_register", str(bad))
    assert code == 1 and result["valid"] is False
    assert {"code": "date_non_iso"}.items() <= result["record_errors"][0].items()  # type: ignore[index,union-attr]


def test_input_errors_exit_2(tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]) -> None:
    code = main(
        [
            "import",
            "--input",
            "rule_register",
            "R",
            str(tmp_path / "nope.csv"),
            "--out",
            str(tmp_path / "o"),
        ]
    )
    assert code == 2
    code = main(
        [
            "import",
            "--input",
            "register",
            "R",
            str(tmp_path / "x.csv"),
            "--out",
            str(tmp_path / "o"),
        ]
    )
    assert code == 2


def test_import_with_declared_date_format(
    tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    src = tmp_path / "r.csv"
    src.write_bytes(rules_csv([rule_row(**{"Entry Date": "9/28/2026"})]))
    code, result = run(
        capsysbinary, "import", "--input", "rule_register", "R", str(src),
        "--date-format", "%m/%d/%Y", "--out", str(tmp_path / "o"),
    )  # fmt: skip
    assert code == 0
    assert result["counts"] == {"empty_padding": 0, "files": 1, "quarantined": 0, "staged": 1}
    code = main(
        ["import", "--input", "rule_register", "R", str(src), "--sheet-date-format", "X",
         "%m/%d/%Y", "--out", str(tmp_path / "o2")]
    )  # fmt: skip
    assert code == 2
