"""M0 must keep working when the optional db extra is not installed.

A subprocess blocks imports of SQLAlchemy, psycopg and Alembic, then runs the
M0 import, validate, export and reconcile commands. `walloc db` must fail with
a clear message instead of a traceback.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from synthetic import rule_row, rules_csv

REPO = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import importlib.abc, json, sys
BLOCKED = ("sqlalchemy", "psycopg", "psycopg_binary", "alembic")

class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"blocked for this test: {name}", name=name)
        return None

sys.meta_path.insert(0, Block())
from water_alloc.cli import main
work = sys.argv[1]
codes = {
    "import": main(["import", "--input", "rule_register", "R1", work + "/r.csv",
                    "--out", work + "/out"]),
    "validate": main(["validate", "--kind", "rule_register", work + "/r.csv"]),
    "export": main(["export", "--staging", work + "/out", "--kind", "rule_register",
                    "--out", work + "/export.csv", "--legacy-snapshot"]),
    "reconcile": main(["reconcile", "--old", work + "/out", "--new", work + "/out",
                       "--out", work + "/rec.json"]),
    "db": main(["db", "show", "00000000-0000-4000-8000-000000000000"]),
}
loaded = sorted(m for m in sys.modules if m.split(".")[0] in BLOCKED)
sys.stderr.write("RESULT " + json.dumps({"codes": codes, "loaded": loaded}) + "\n")
"""


def test_m0_commands_run_without_database_libraries(tmp_path: Path) -> None:
    (tmp_path / "r.csv").write_bytes(rules_csv([rule_row()]))
    completed = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(tmp_path)],
        cwd=REPO,
        capture_output=True,
        timeout=120,
        check=False,
    )
    err = completed.stderr.decode("utf-8", "replace")
    line = next(x for x in err.splitlines() if x.startswith("RESULT "))
    result = json.loads(line.removeprefix("RESULT "))
    assert result["codes"] == {"import": 0, "validate": 0, "export": 0, "reconcile": 0, "db": 2}
    assert result["loaded"] == []
    assert "the db extra is not installed" in err
    assert (tmp_path / "export.csv").is_file()
