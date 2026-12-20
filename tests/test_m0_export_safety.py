"""Additional PR #1 checks. Uses the committed synthetic fixture only."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from water_alloc.cli import main

FIXTURE = Path(__file__).resolve().parents[1] / "water-allocation-context/design/SyntheticRules.csv"


@pytest.fixture
def batch(tmp_path: Path) -> Path:
    assert (
        main(["import", "--input", "rule_register", "Rules", str(FIXTURE), "--out", str(tmp_path)])
        == 0
    )
    return tmp_path


def export(batch: Path, target: Path, kind: str = "rule_register", *flags: str) -> int:
    return main(["export", "--staging", str(batch), "--kind", kind, "--out", str(target), *flags])


def test_absent_kind_must_not_replace_existing_log(batch: Path) -> None:
    output = batch / "log.csv"
    output.write_bytes(b"previous log")
    code = export(batch, output, "search_log")
    assert (code, output.read_bytes() == b"previous log") == (2, True)


def test_report_replace_failure_preserves_previous_pair(batch: Path) -> None:
    output = batch / "rules.csv"
    report = batch / "rules.csv.report.json"
    assert export(batch, output) == 0
    before = output.read_bytes(), report.read_bytes()
    original_replace = Path.replace

    def fail_once(path: Path, target: Path) -> Path:
        nonlocal failed
        if target == report and not failed:
            failed = True
            raise PermissionError("simulated locked report")
        return original_replace(path, target)

    failed = False
    with patch.object(Path, "replace", fail_once):
        code = export(batch, output, "rule_register", "--bom")
    assert code == 2
    assert before == (output.read_bytes(), report.read_bytes())


def test_quarantine_is_visible_on_empty_strict_export(batch: Path) -> None:
    source = batch / "invalid.csv"
    source.write_bytes(FIXTURE.read_bytes().replace(b"2026-12-19", b"2026-14-09"))
    bad = batch / "bad"
    assert (
        main(["import", "--input", "rule_register", "Rules", str(source), "--out", str(bad)]) == 0
    )
    manifest = json.loads((bad / "deterministic/manifest.json").read_text())
    assert manifest["counts"]["quarantined"] == 2
    output = batch / "rules.csv"
    assert export(batch, output) == 0
    before = output.read_bytes()
    code = export(bad, output, "rule_register", "--sheet", "Rules")
    assert code != 0 and output.read_bytes() == before
