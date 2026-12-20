"""Independent regression tests for PR #1. Copy into tests/ and run pytest.
These tests express the desired behavior. They fail at e230096.
Only synthetic inputs are used.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parents[1] / "water-allocation-context/design/SyntheticRules.csv"


def cli(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "water_alloc.cli", *map(str, args)],
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )


def stage(folder: Path, source: Path = FIXTURE) -> None:
    result = cli("import", "--input", "rule_register", "Rules", source, "--out", folder)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["counts"]["staged"] == 2


def export(folder: Path, target: Path, sheet: str = "Rules") -> subprocess.CompletedProcess[str]:
    return cli(
        "export", "--staging", folder, "--kind", "rule_register", "--sheet", sheet, "--out", target
    )


def test_unknown_sheet_preserves_existing_output(tmp_path: Path) -> None:
    stage(tmp_path)
    target = tmp_path / "rules.csv"
    assert export(tmp_path, target).returncode == 0
    before = target.read_bytes()
    result = export(tmp_path, target, "Ruless")
    assert (result.returncode, target.read_bytes() == before) == (2, True)


def test_truncated_staging_is_rejected(tmp_path: Path) -> None:
    stage(tmp_path)
    staged = tmp_path / "deterministic/staged.jsonl"
    staged.write_bytes(staged.read_bytes().splitlines(keepends=True)[0])
    target = tmp_path / "rules.csv"
    result = export(tmp_path, target)
    assert result.returncode != 0 and not target.exists()


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\u0085"])
def test_unicode_evidence_survives_storage(tmp_path: Path, separator: str) -> None:
    source = tmp_path / "input.csv"
    original = FIXTURE.read_bytes()
    changed = original.replace(
        b"During Alert, irrigation deliveries shall",
        ("During Alert," + separator + " irrigation deliveries shall").encode(),
    )
    assert changed != original
    source.write_bytes(changed)
    stage(tmp_path, source)
    target = tmp_path / "rules.csv"
    result = export(tmp_path, target)
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == changed


def test_duplicate_input_order_is_stable_or_rejected(tmp_path: Path) -> None:
    outcomes: list[tuple[int, str]] = []
    for a, b in [("A", "B"), ("B", "A")]:
        result = cli(
            "import",
            "--input",
            "rule_register",
            a,
            FIXTURE,
            "--input",
            "rule_register",
            b,
            FIXTURE,
            "--out",
            tmp_path / a,
        )
        assert result.returncode in (0, 2)
        batch = json.loads(result.stdout)["import_batch_id"] if result.returncode == 0 else ""
        outcomes.append((result.returncode, batch))
    assert outcomes[0] == outcomes[1]
