"""Load behaviour against real PostgreSQL.

Proposal scenarios 2-7 and 15-17, and brief acceptance cases 1-4.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from water_alloc.cli import main as walloc
from water_alloc.contracts.model import Kind
from water_alloc.db import schema as s
from water_alloc.db.loader import LoadError, batch_summary, find_attempt, load_snapshot
from water_alloc.legacy_import.integrity import DETERMINISTIC
from water_alloc.legacy_import.reconcile import reconcile

from db.dbfixtures import derived_synthetic_rules, edit_json, edit_jsonl, snapshot, stage
from db.pgharness import PgDatabase
from synthetic import EVIDENCE, HL, csv_bytes, dict_rows, historical_row, rule_row, rules_csv

ACTOR = "fixture-tester"


def _rows(db: PgDatabase, sql: str, **params: Any) -> list[dict[str, Any]]:
    with db.engine("owner").connect() as conn:
        return [dict(r._mapping) for r in conn.execute(sa.text(sql), params)]  # pyright: ignore[reportPrivateUsage]


def _artifact(db: PgDatabase, batch: str, name: str) -> bytes:
    with db.engine("owner").connect() as conn:
        return bytes(
            conn.execute(
                sa.select(s.import_artifact.c.content).where(
                    s.import_artifact.c.batch_id == batch, s.import_artifact.c.name == name
                )
            ).scalar_one()
        )


# --- brief case 1 / proposal 3, 4: two readings coexist; retry adds nothing -------------------
def test_same_file_two_readings_coexist_and_retry_adds_nothing(
    db: PgDatabase, tmp_path: Path
) -> None:
    data = derived_synthetic_rules()
    undeclared = snapshot(stage(tmp_path, data, out="a"))
    declared = snapshot(stage(tmp_path, data, out="b", date_format="%m/%d/%Y"))
    app = db.engine("app")
    first = load_snapshot(app, undeclared, ACTOR)
    second = load_snapshot(app, declared, ACTOR)
    assert (first.outcome, second.outcome) == ("inserted", "inserted")
    assert first.batch_id != second.batch_id

    occurrences = _rows(
        db,
        "SELECT batch_id::text, record_id::text, ordinal, disposition, "
        "normalized->>'Entry Date' AS entry FROM walloc.import_record ORDER BY batch_id, ordinal",
    )
    assert len(occurrences) == 4
    assert len({o["record_id"] for o in occurrences}) == 2
    assert sorted(o["disposition"] for o in occurrences) == [
        "quarantined",
        "staged",
        "staged",
        "staged",
    ]
    ambiguous = next(o for o in occurrences if o["disposition"] == "quarantined")
    assert (ambiguous["batch_id"], ambiguous["ordinal"], ambiguous["entry"]) == (
        first.batch_id,
        1,
        None,
    )
    codes = _rows(
        db,
        "SELECT code FROM walloc.import_issue WHERE batch_id = :b AND record_id = :r",
        b=first.batch_id,
        r=ambiguous["record_id"],
    )
    assert "date_ambiguous" in {c["code"] for c in codes}
    reread = next(o for o in occurrences if o["batch_id"] == second.batch_id and o["ordinal"] == 1)
    assert (reread["disposition"], reread["entry"]) == ("staged", "2026-03-04")

    before = db.counts()
    again = [load_snapshot(app, declared, ACTOR), load_snapshot(app, undeclared, ACTOR)]
    assert [r.outcome for r in again] == ["replayed", "replayed"]
    after = db.counts()
    assert after["import_record"] == before["import_record"] == 4
    assert after["import_attempt"] == before["import_attempt"] + 2
    assert after["audit_event"] == before["audit_event"] + 2
    changed = {k for k in after if after[k] != before[k]}
    assert changed == {"import_attempt", "audit_event"}


# --- brief case 2: both staged, different meaning ---------------------------------------------
def test_both_staged_with_different_meaning_are_preserved_separately(
    db: PgDatabase, tmp_path: Path
) -> None:
    data = derived_synthetic_rules()
    dmy = snapshot(stage(tmp_path, data, out="dmy", date_format="%d/%m/%Y"))
    mdy = snapshot(stage(tmp_path, data, out="mdy", date_format="%m/%d/%Y"))
    app = db.engine("app")
    batches = [load_snapshot(app, dmy, ACTOR).batch_id, load_snapshot(app, mdy, ACTOR).batch_id]
    rows = _rows(
        db,
        "SELECT batch_id::text, record_id::text, disposition, content_sha256, "
        "normalized->>'Entry Date' AS entry FROM walloc.import_record WHERE ordinal = 1",
    )
    by_batch = {r["batch_id"]: r for r in rows}
    assert by_batch[batches[0]]["entry"] == "2026-04-03"
    assert by_batch[batches[1]]["entry"] == "2026-03-04"
    assert by_batch[batches[0]]["record_id"] == by_batch[batches[1]]["record_id"]
    assert by_batch[batches[0]]["disposition"] == by_batch[batches[1]]["disposition"] == "staged"
    # Same raw content and disposition: only the normalized reading differs.
    assert by_batch[batches[0]]["content_sha256"] == by_batch[batches[1]]["content_sha256"]


def test_m0_reconcile_reports_reinterpreted_rows_as_unchanged(tmp_path: Path) -> None:
    """Documents the M0 hazard M1b must fix (see the xfail below)."""
    data = derived_synthetic_rules()
    a = snapshot(stage(tmp_path, data, out="a"))
    b = snapshot(stage(tmp_path, data, out="b", date_format="%m/%d/%Y"))
    result = reconcile(
        list(a.staged + a.quarantined), list(b.staged + b.quarantined), a.batch_id, b.batch_id
    )
    assert result["summary"] == {"unchanged": 2}


@pytest.mark.xfail(strict=True, reason="M1b: compare disposition and normalized values")
def test_future_m1b_reconciliation_flags_changed_readings(tmp_path: Path) -> None:
    data = derived_synthetic_rules()
    a = snapshot(stage(tmp_path, data, out="a", date_format="%d/%m/%Y"))
    b = snapshot(stage(tmp_path, data, out="b", date_format="%m/%d/%Y"))
    result = reconcile(
        list(a.staged + a.quarantined), list(b.staged + b.quarantined), a.batch_id, b.batch_id
    )
    assert result["summary"].get("unchanged", 0) < 2


# --- proposal 2: projections equal the snapshot, artifacts are exact -----------------------------
def test_projections_and_artifacts_match_the_snapshot(db: PgDatabase, tmp_path: Path) -> None:
    rows = [
        rule_row(**{"Rule ID": "1"}),
        rule_row(**{"Rule ID": "2", "Exact Original-Language Evidence": EVIDENCE["Arabic"]}),
        rule_row(**{"Rule ID": "3", "Source Location": "Article 9"}),
    ]
    historical = csv_bytes(HL, dict_rows(HL, [historical_row()]))
    snap = snapshot(
        stage(
            tmp_path,
            rules_csv(rows),
            out="p",
            extra=[(Kind.HISTORICAL_SOURCE_LOG, "Historical Log", "hist.csv", historical)],
        )
    )
    result = load_snapshot(db.engine("app"), snap, ACTOR)
    for name, data in snap.artifacts.items():
        assert _artifact(db, result.batch_id, name) == data
    stored = {
        r["record_id"]: r
        for r in _rows(
            db,
            "SELECT record_id::text, fields, extra, normalized, raw_cells, legacy_keys, "
            "disposition, kind FROM walloc.import_record",
        )
    }
    for record in snap.staged + snap.quarantined:
        row = stored[record["import_record_id"]]
        for key in (
            "fields",
            "extra",
            "normalized",
            "raw_cells",
            "legacy_keys",
            "disposition",
            "kind",
        ):
            assert row[key] == record[key], key
    per_sheet = _rows(
        db,
        "SELECT sheet, kind, staged_count, quarantined_count, padding_count "
        "FROM walloc.import_file ORDER BY sheet",
    )
    assert [r["sheet"] for r in per_sheet] == ["Historical Log", "R1"]
    summary = batch_summary(db.engine("app"), result.batch_id)
    assert summary is not None and summary["issues"]["incomplete_projections"] == 0


# --- proposal 5, 6, 7 and brief case 4: conflicts and tampering ----------------------------------
def test_rename_is_rejected_as_provenance_only_and_preserved(
    db: PgDatabase, tmp_path: Path
) -> None:
    data = derived_synthetic_rules()
    original = snapshot(stage(tmp_path, data, out="a"))
    renamed = snapshot(stage(tmp_path, data, out="b", file_name="dates_fixture_v2.csv"))
    app = db.engine("app")
    load_snapshot(app, original, ACTOR)
    before = db.counts()
    with pytest.raises(LoadError) as info:
        load_snapshot(app, renamed, ACTOR)
    error = info.value
    assert (error.outcome, error.conflict_class, error.recorded) == (
        "rejected_conflict",
        "provenance_only",
        True,
    )
    after = db.counts()
    for table in (
        "import_batch",
        "import_record",
        "import_issue",
        "import_artifact",
        "import_file",
    ):
        assert after[table] == before[table], table
    assert after["import_attempt_artifact"] == before["import_attempt_artifact"] + 6
    kept = {
        r["name"]: bytes(r["content"])
        for r in _rows(
            db,
            "SELECT name, content FROM walloc.import_attempt_artifact WHERE attempt_id = :a",
            a=error.attempt_id,
        )
    }
    assert kept == dict(renamed.artifacts)
    assert _artifact(db, original.batch_id, "manifest.json") == original.artifacts["manifest.json"]
    attempt = find_attempt(app, error.attempt_id)
    assert attempt is not None and attempt["conflict_class"] == "provenance_only"


def test_same_batch_with_different_records_is_a_content_conflict(
    db: PgDatabase, tmp_path: Path
) -> None:
    data = derived_synthetic_rules()
    app = db.engine("app")
    load_snapshot(app, snapshot(stage(tmp_path, data, out="a")), ACTOR)
    variant = stage(tmp_path, data, out="b")

    # Same IDs, content, readings, dispositions and counts; only a source-derived claim the
    # snapshot cannot prove (a record's byte digest) differs, as another reader version
    # might produce. Every plan check passes. (A reworded issue detail used to serve here;
    # since M1A-005 issues are recomputed and such a variant is rejected as inconsistent.)
    def redigest(records: list[dict[str, Any]]) -> None:
        records[0]["record_sha256"] = "e" * 64

    edit_jsonl(variant, "quarantine.jsonl", redigest)
    with pytest.raises(LoadError) as info:
        load_snapshot(app, snapshot(variant), ACTOR)
    assert (info.value.outcome, info.value.conflict_class) == ("rejected_conflict", "content")
    assert db.counts()["import_batch"] == 1


@pytest.mark.parametrize(
    ("tamper", "code"),
    [
        (
            lambda out: edit_jsonl(
                out,
                "staged.jsonl",
                lambda rs: rs[0].update(import_record_id="00000000-0000-5000-8000-0000000000aa"),
            ),
            "record_id_mismatch",
        ),
        (
            lambda out: edit_jsonl(
                out, "staged.jsonl", lambda rs: rs[0].update(content_sha256="1" * 64)
            ),
            "content_hash_mismatch",
        ),
        (
            lambda out: edit_json(
                out, "profile.json", lambda p: p["files"][0]["counts"].update(staged=9)
            ),
            "count_mismatch",
        ),
        (
            lambda out: (
                (out / DETERMINISTIC / "crosswalk_proposed.csv").write_bytes(
                    (out / DETERMINISTIC / "crosswalk_proposed.csv")
                    .read_bytes()
                    .replace(b"unique", b"missing", 1)
                ),
                _reseal(out),
            ),
            "crosswalk_mismatch",
        ),
    ],
    ids=["record-id", "content-digest", "profile-totals", "crosswalk"],
)
def test_tampered_snapshot_is_rejected_without_batch_rows(
    db: PgDatabase, tmp_path: Path, tamper: Any, code: str
) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="t")
    tamper(out)
    with pytest.raises(LoadError) as info:
        load_snapshot(db.engine("app"), snapshot(out), ACTOR)
    assert (info.value.outcome, info.value.code, info.value.recorded) == (
        "rejected_inconsistent",
        code,
        True,
    )
    counts = db.counts()
    assert counts["import_batch"] == counts["import_record"] == 0
    assert counts["import_attempt"] == 1


def _reseal(out: Path) -> None:
    from db.dbfixtures import reseal

    reseal(out)


def test_loaded_bytes_are_the_verified_snapshot_after_source_mutation(
    db: PgDatabase, tmp_path: Path
) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="m")
    snap = snapshot(out)
    for path in (out / DETERMINISTIC).iterdir():
        path.write_bytes(b"replaced after verification\n")
    for path in (tmp_path / "src_m").iterdir():
        path.write_bytes(b"replaced source\n")
    result = load_snapshot(db.engine("app"), snap, ACTOR)
    for name, data in snap.artifacts.items():
        assert _artifact(db, result.batch_id, name) == data


def test_unsupported_contract_is_rejected(db: PgDatabase, tmp_path: Path) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="c")
    edit_json(out, "manifest.json", lambda m: m.update(contract_version="9.9.9"))
    with pytest.raises(LoadError) as info:
        load_snapshot(db.engine("app"), snapshot(out), ACTOR)
    assert (info.value.outcome, info.value.code) == ("rejected_unsupported", "contract_unsupported")
    assert db.counts()["import_batch"] == 0


# --- brief case 3: U+0000 -----------------------------------------------------------------------
def test_null_character_cases(db: PgDatabase, tmp_path: Path) -> None:
    real_nul = rule_row(
        **{"Rule ID": "1", "Exact Original-Language Evidence": "Artículo 8\x00 bis"}
    )
    literal = rule_row(
        **{"Rule ID": "2", "Exact Original-Language Evidence": "texto \\u0000 literal"}
    )
    nul_key = rule_row(**{"Rule ID": "3\x00", "Country": "Spa\x00in"})
    data = rules_csv([real_nul, literal, nul_key]) + b'4,"malformed\x00 text"x,QA\r\n'
    out = stage(tmp_path, data, out="nul_cases")  # "nul" is a Windows device name
    snap = snapshot(out)
    result = load_snapshot(db.engine("app"), snap, ACTOR)
    assert result.incomplete["records"] == 3
    assert result.incomplete["crosswalk"] == 1

    rows = {
        r["ordinal"]: r
        for r in _rows(
            db,
            "SELECT ordinal, record_shape, disposition, projection_complete, "
            "unrepresentable_columns, fields, raw_text, content_sha256, "
            "fields->>'Exact Original-Language Evidence' AS evidence "
            "FROM walloc.import_record ORDER BY ordinal",
        )
    }
    assert set(rows) == {1, 2, 3, 4}
    assert rows[1]["projection_complete"] is False and rows[1]["fields"] is None
    assert "fields" in rows[1]["unrepresentable_columns"]
    assert rows[1]["disposition"] == "staged" and rows[1]["content_sha256"] is not None
    assert rows[2]["projection_complete"] is True
    assert rows[2]["evidence"] == "texto \\u0000 literal"
    assert rows[3]["projection_complete"] is False
    assert (rows[4]["record_shape"], rows[4]["disposition"]) == ("fragment", "quarantined")
    assert rows[4]["projection_complete"] is False and rows[4]["raw_text"] is None
    assert rows[4]["unrepresentable_columns"] == ["raw_text"]

    crosswalk = _rows(
        db,
        "SELECT workbook_rule_id, country, projection_complete FROM walloc.crosswalk_proposal "
        "WHERE NOT projection_complete",
    )
    assert len(crosswalk) == 1 and crosswalk[0]["workbook_rule_id"] is None

    # Exact bytes, counts and review visibility.
    for name, value in snap.artifacts.items():
        assert _artifact(db, result.batch_id, name) == value
    summary = batch_summary(db.engine("app"), result.batch_id)
    assert summary is not None
    assert sum(sheet["records"] for sheet in summary["sheets"]) == 4
    assert sum(sheet["incomplete_projections"] for sheet in summary["sheets"]) == 3
    staged_line = _artifact(db, result.batch_id, "staged.jsonl").split(b"\n")[0]
    assert (
        b"\\u0000" in staged_line
        and json.loads(staged_line)["fields"]["Exact Original-Language Evidence"]
        == "Artículo 8\x00 bis"
    )


def test_unrepresentable_header_label_is_visible_in_file_and_issue_projection(
    db: PgDatabase, tmp_path: Path
) -> None:
    from synthetic import RR

    header = [*RR, "Notes\x00"]
    body = [[*dict_rows(RR, [rule_row()])[0], "note"]]
    out = stage(tmp_path, csv_bytes(header, body), out="h")
    result = load_snapshot(db.engine("app"), snapshot(out), ACTOR)
    assert result.incomplete["files"] == 1 and result.incomplete["records"] == 1
    file_row = _rows(db, "SELECT unrepresentable_columns FROM walloc.import_file")[0]
    assert "header_profile" in file_row["unrepresentable_columns"]
    issue = _rows(
        db,
        "SELECT code, field, projection_complete FROM walloc.import_issue "
        "WHERE code = 'unexpected_column_value'",
    )
    assert issue and issue[0]["field"] is None and issue[0]["projection_complete"] is False


def test_unrepresentable_key_rejects_the_whole_batch(db: PgDatabase, tmp_path: Path) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="k", sheet="R\x001")
    with pytest.raises(LoadError) as info:
        load_snapshot(db.engine("app"), snapshot(out), ACTOR)
    assert (info.value.outcome, info.value.code) == (
        "rejected_unrepresentable",
        "key_unrepresentable",
    )
    counts = db.counts()
    assert counts["import_batch"] == 0 and counts["import_attempt"] == 1


# --- proposal 15, 16: Unicode and paging -------------------------------------------------------
def test_unicode_round_trip_and_code_point_ordering(db: PgDatabase, tmp_path: Path) -> None:
    texts = {
        "separators": "line\u2028para\u2029next\u0085end",
        "rtl": EVIDENCE["Hebrew"] + " " + EVIDENCE["Arabic"],
        "combining": "Cafe\u0301 n\u0303",
        "emoji": "💧🚰",
        "han": EVIDENCE["Chinese"],
    }
    rows = [
        rule_row(**{"Rule ID": str(i + 1), "Exact Original-Language Evidence": text})
        for i, text in enumerate(texts.values())
    ]
    cp1252 = rules_csv([rule_row(**{"Exact Original-Language Evidence": "Año – “riego” €"})])
    cp1252 = cp1252.decode("utf-8").encode("cp1252")
    sheets = ["Zeta", "Ärger", "éclair", "日本", "a-lower"]
    extra = [
        (Kind.RULE_REGISTER, name, f"{i}.csv", rules_csv([rule_row(**{"Rule ID": str(10 + i)})]))
        for i, name in enumerate(sheets[1:])
    ]
    out = stage(tmp_path, rules_csv(rows), out="u", sheet=sheets[0], extra=extra)
    snap = snapshot(out)
    load_snapshot(db.engine("app"), snap, ACTOR)
    stored = {
        r["ordinal"]: r["evidence"]
        for r in _rows(
            db,
            "SELECT ordinal, fields->>'Exact Original-Language Evidence' AS evidence "
            "FROM walloc.import_record WHERE sheet = 'Zeta'",
        )
    }
    assert [stored[i + 1] for i in range(len(texts))] == list(texts.values())
    ordered = [r["sheet"] for r in _rows(db, "SELECT sheet FROM walloc.import_file ORDER BY sheet")]
    assert ordered == sorted(sheets)

    source = tmp_path / "cp1252.csv"
    source.write_bytes(cp1252)
    from water_alloc.legacy_import.pipeline import run_import
    from water_alloc.legacy_import.stager import InputSpec

    run_import([InputSpec(Kind.RULE_REGISTER, "Legacy", source, "cp1252")], tmp_path / "cp")
    legacy = load_snapshot(db.engine("app"), snapshot(tmp_path / "cp"), ACTOR)
    value = _rows(
        db,
        "SELECT fields->>'Exact Original-Language Evidence' AS e, f.encoding_used "
        "FROM walloc.import_record r JOIN walloc.import_file f USING (batch_id, sheet) "
        "WHERE r.batch_id = :b",
        b=legacy.batch_id,
    )
    assert value == [{"e": "Año – “riego” €", "encoding_used": "cp1252"}]


def test_682_sibling_rows_page_stably_by_sheet_and_ordinal(db: PgDatabase, tmp_path: Path) -> None:
    from synthetic import sibling_rows

    snap = snapshot(stage(tmp_path, rules_csv(sibling_rows()), out="sib"))
    result = load_snapshot(db.engine("app"), snap, ACTOR)
    assert result.counts["records"] == 682
    seen: list[int] = []
    cursor: tuple[str, int] = ("", 0)
    with db.engine("app").connect() as conn:
        while True:
            page = conn.execute(
                sa.text(
                    "SELECT sheet, ordinal FROM walloc.import_record WHERE batch_id = :b "
                    "AND (sheet, ordinal) > (:s, :o) ORDER BY sheet, ordinal LIMIT 50"
                ),
                {"b": result.batch_id, "s": cursor[0], "o": cursor[1]},
            ).all()
            if not page:
                break
            seen.extend(row.ordinal for row in page)
            cursor = (page[-1].sheet, page[-1].ordinal)
    assert seen == list(range(1, 683))


# --- proposal 17 and CLI ----------------------------------------------------------------------
def _cli_env(monkeypatch: pytest.MonkeyPatch, db: PgDatabase) -> str:
    url = db.url("app").render_as_string(hide_password=False)
    monkeypatch.setenv("WA_DATABASE_URL", url)
    password = db.url("app").password
    assert isinstance(password, str)
    return password


def test_cli_load_show_attempt_and_integrity_rejection(
    db: PgDatabase,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
) -> None:
    password = _cli_env(monkeypatch, db)
    out = stage(tmp_path, derived_synthetic_rules(), out="cli")

    def run(*argv: str) -> tuple[int, dict[str, Any], str]:
        code = walloc(list(argv))
        captured = capsysbinary.readouterr()
        text = captured.out.decode("utf-8")
        err = captured.err.decode("utf-8", "replace")
        assert password not in text and password not in err
        return code, (json.loads(text) if text.strip() else {}), err

    assert run("db", "load", "--staging", str(out), "--actor", "  ")[0] == 2
    code, loaded, _ = run("db", "load", "--staging", str(out), "--actor", ACTOR, "--label", "demo")
    assert (code, loaded["outcome"]) == (0, "inserted")
    code, replayed, _ = run("db", "load", "--staging", str(out), "--actor", ACTOR)
    assert (code, replayed["outcome"]) == (0, "replayed")
    code, shown, _ = run("db", "show", loaded["batch_id"])
    assert code == 0 and [a["outcome"] for a in shown["attempts"]] == ["inserted", "replayed"]
    code, attempt, _ = run("db", "attempt", loaded["attempt_id"])
    assert code == 0 and attempt["actor_authenticated"] is False
    assert attempt["actor_label"] == ACTOR
    assert run("db", "attempt", "00000000-0000-4000-8000-000000000000")[0] == 1

    staged = out / DETERMINISTIC / "staged.jsonl"
    staged.write_bytes(staged.read_bytes().replace(b"Spain", b"Spein", 1))
    code, rejected, err = run("db", "load", "--staging", str(out), "--actor", ACTOR)
    assert (code, rejected["outcome"], rejected["attempt_recorded"]) == (
        1,
        "rejected_integrity",
        True,
    )
    assert "checksum" in err


def test_cli_requires_url_in_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.delenv("WA_DATABASE_URL", raising=False)
    assert walloc(["db", "load", "--staging", str(tmp_path), "--actor", ACTOR]) == 2
    assert "WA_DATABASE_URL is not set" in capsys.readouterr().err
