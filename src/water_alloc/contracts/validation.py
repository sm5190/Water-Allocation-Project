"""Field and record validation in two separate modes.

* ``strict`` - acceptance test for newly generated exports. Every contract
  violation is an error.
* ``legacy`` - tolerant profiling of historical workbook rows. Problems are
  reported; only errors (structural damage, quarantine-level blanks, dates
  that cannot be read without guessing) send a record to quarantine. Unknown
  legacy vocabulary is preserved and reported, never translated or corrected.

Every issue code belongs to one category (``ISSUE_CATEGORY``):

* ``structural`` - the record or file cannot be read reliably.
* ``legacy_inconsistency`` - recoverable departures from the contract.
* ``research_uncertainty`` - the source or the researcher records doubt.
* ``unresolved_requirement`` - a methodology requirement whose
  representation is still an open decision; never satisfied by inference.
* ``observation`` - informational facts about bytes or formatting.

Validators never modify a value. They return typed ``normalized`` values only
where the raw value is already unambiguous (exact vocabulary, ISO date,
positive integer); otherwise the normalized value is ``None`` and an issue
explains why.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from water_alloc.contracts.model import CONTRACT, Contract, FieldSpec, Kind

Severity = Literal["error", "warning", "info"]
Mode = Literal["strict", "legacy"]

# code -> (legacy severity, strict severity). "mandatory_blank" is resolved per field.
ISSUE_SEVERITY: dict[str, tuple[Severity, Severity]] = {
    "conditional_blank": ("warning", "error"),
    "rule_id_not_positive_integer": ("warning", "error"),
    "provision_id_format": ("warning", "error"),
    "initials_format": ("warning", "error"),
    "date_invalid": ("error", "error"),
    "date_ambiguous": ("error", "error"),
    "date_non_iso": ("error", "error"),
    "year_format": ("warning", "error"),
    "operative_date_format": ("warning", "error"),
    "vocab_variant": ("warning", "error"),
    "vocab_unknown": ("warning", "error"),
    "url_format": ("warning", "error"),
    "source_file_naming": ("warning", "error"),
    "pdf_page_missing": ("warning", "error"),
    "hours_format": ("warning", "error"),
    "hours_not_half_step": ("info", "info"),
    "formula_like": ("warning", "warning"),
    "signed_numeric_value": ("info", "info"),
    "possible_evidence_encoding_loss": ("warning", "warning"),
    "date_declared_format": ("info", "error"),
    "discovery_provenance_unresolved": ("info", "error"),
    "unicode_not_nfc": ("info", "info"),
    "surrounding_whitespace": ("info", "warning"),
    "additional_info_needed": ("info", "info"),
    "additional_info_misplaced": ("warning", "error"),
    "unclear_without_needs_review": ("warning", "error"),
    "issue_flag_inconsistent": ("warning", "error"),
    "completion_predicate_unmet": ("warning", "error"),
    # Raised by the stager (record structure and cross-record checks).
    "cell_count_short": ("error", "error"),
    "cell_count_long": ("error", "error"),
    "trailing_blank_cells": ("info", "info"),
    "csv_parse_error": ("error", "error"),
    "kind_header_mismatch": ("error", "error"),
    "unexpected_column_value": ("warning", "error"),
    "rule_id_duplicate_in_sheet": ("warning", "error"),
    "rule_id_cross_sheet_collision": ("warning", "error"),
    "country_name_variant": ("warning", "error"),
    # File-level codes.
    "no_header": ("error", "error"),
    "encoding_rejected": ("error", "error"),
    "bom_present": ("info", "info"),
    "declared_cp1252_but_valid_utf8": ("warning", "warning"),
    "line_endings_mixed": ("info", "warning"),
    "header_missing_column": ("warning", "error"),
    "header_alias_used": ("warning", "error"),
    "header_case_variant": ("warning", "error"),
    "header_whitespace": ("info", "error"),
    "header_order_differs": ("info", "error"),
    "header_duplicate_column": ("error", "error"),
    "unexpected_column": ("warning", "error"),
}

ISSUE_CATEGORY: dict[str, str] = {
    **dict.fromkeys(
        (
            "cell_count_short",
            "cell_count_long",
            "csv_parse_error",
            "kind_header_mismatch",
            "no_header",
            "encoding_rejected",
            "header_duplicate_column",
        ),
        "structural",
    ),
    **dict.fromkeys(
        ("additional_info_needed", "unclear_without_needs_review"), "research_uncertainty"
    ),
    "discovery_provenance_unresolved": "unresolved_requirement",
    **dict.fromkeys(
        (
            "bom_present",
            "unicode_not_nfc",
            "surrounding_whitespace",
            "trailing_blank_cells",
            "line_endings_mixed",
            "hours_not_half_step",
            "header_whitespace",
            "header_order_differs",
            "signed_numeric_value",
            "date_declared_format",
        ),
        "observation",
    ),
}
# Everything else (blanks, formats, vocabulary, dates, collisions, header variants,
# formula-like cells) is a recoverable legacy inconsistency.
for _code in [*ISSUE_SEVERITY, "mandatory_blank"]:
    ISSUE_CATEGORY.setdefault(_code, "legacy_inconsistency")

PLACEHOLDERS = frozenset({"N/A", "Not stated", "Unclear"})
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
ADDITIONAL_INFO = "additional information needed"

_RULE_ID = re.compile(r"^[1-9][0-9]*$")
_PROVISION_ID = re.compile(r"^[^\s_]+_[^\s]+_P[0-9]{2,}$")
_INITIALS = re.compile(r"^[A-Za-z]{2,4}$")
_ISO_DATE = re.compile(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$")
_DMY_OR_MDY = re.compile(r"^([0-9]{1,2})[/.\-]([0-9]{1,2})[/.\-]([0-9]{2,4})$")
_YEAR = re.compile(r"^[0-9]{4}$")
_URL = re.compile(r"^https?://\S+$")
_PDF_PAGE = re.compile(r"PDF p\.\s*[0-9]+")
_HOURS = re.compile(r"^[0-9]+(\.[0-9]+)?$")
# A sign followed by a plain quantity and optional unit words: "-20%", "+34 hm³",
# "-7.000 metros cúbicos", "-5 m³/s". Anything else after a sign (cell
# references, operators, function calls) is treated as a spreadsheet expression.
_NUMBER = r"[0-9](?:[0-9.,\u00a0\u202f']*[0-9])?"
_UNIT = r"(?:[^\W\d_]|[³²¹°])(?:[^\W\d_]|[³²¹°./])*"
# Characters lost in a lossy re-encoding usually become "?" (one per character)
# or U+FFFD. A run of two or more "?" is suspicious unless it directly follows a
# word and ends it, as in emphatic punctuation ("allowed??", "¿Qué??").
_QUESTION_RUN = re.compile(r"\?{2,}")
_REPLACEMENT_CHARACTER = "\ufffd"
_SIGNED_QUANTITY = re.compile(rf"^[+-] ?{_NUMBER}(?: ?[%‰])?(?:\s+{_UNIT})*$")

# Legacy date formats that may be declared per sheet. Each names day, month and
# a four-digit year exactly once, so a declared format never needs a guess.
LEGACY_DATE_FORMATS = frozenset(
    {
        "%m/%d/%Y",
        "%d/%m/%Y",
        "%Y/%m/%d",
        "%m-%d-%Y",
        "%d-%m-%Y",
        "%d.%m.%Y",
        "%m.%d.%Y",
    }
)


@dataclass(frozen=True)
class Issue:
    code: str
    severity: Severity
    field: str | None
    detail: str

    def to_json(self) -> dict[str, Any]:
        return {
            "category": ISSUE_CATEGORY[self.code],
            "code": self.code,
            "severity": self.severity,
            "field": self.field,
            "detail": self.detail,
        }


def make_issue(code: str, mode: Mode, field: str | None, detail: str) -> Issue:
    legacy, strict = ISSUE_SEVERITY[code]
    return Issue(code, legacy if mode == "legacy" else strict, field, detail)


def is_blank(value: str | None) -> bool:
    return value is None or value.strip() == ""


def is_signed_numeric(value: str) -> bool:
    """A leading + or - that begins an ordinary signed quantity such as -20%."""
    return _SIGNED_QUANTITY.match(value) is not None


def encoding_loss_signals(value: str) -> dict[str, int]:
    """Count signs that characters were lost before the value reached the workbook.

    Returns an empty dict when nothing is suspicious. Never changes the value.
    """
    replacement = value.count(_REPLACEMENT_CHARACTER)
    runs = 0
    for match in _QUESTION_RUN.finditer(value):
        before = value[match.start() - 1] if match.start() > 0 else ""
        after = value[match.end()] if match.end() < len(value) else ""
        follows_word = before != "" and (before.isalnum() or before in ")]»\"'")
        ends_a_word = follows_word and not after.isalnum()
        if not ends_a_word:
            runs += 1
    signals: dict[str, int] = {}
    if runs:
        signals["question_mark_runs"] = runs
    if replacement:
        signals["replacement_characters"] = replacement
    return signals


def is_formula_like(value: str) -> bool:
    """Starts like a spreadsheet expression. Signed plain quantities are excluded."""
    return value.startswith(FORMULA_PREFIXES) and not is_signed_numeric(value)


def validate_date_format(date_format: str) -> str:
    if date_format not in LEGACY_DATE_FORMATS:
        options = ", ".join(sorted(LEGACY_DATE_FORMATS))
        raise ValueError(f"unsupported legacy date format {date_format!r}; use one of {options}")
    return date_format


def classify_date(value: str, date_format: str | None = None) -> tuple[str | None, str | None]:
    """Return (iso_value, issue_code).

    ISO dates give (iso, None). A value read with a declared legacy format gives
    (iso, "date_declared_format"). Otherwise the ISO value is None and the code
    says why; nothing is guessed.
    """
    text = value.strip()
    match = _ISO_DATE.match(text)
    if match:
        try:
            date(int(match[1]), int(match[2]), int(match[3]))
        except ValueError:
            return None, "date_invalid"
        return text, None
    if date_format is not None:
        try:
            parsed = datetime.strptime(text, date_format).date()
        except ValueError:
            return None, "date_invalid"
        return parsed.isoformat(), "date_declared_format"
    other = _DMY_OR_MDY.match(text)
    if other:
        first, second = int(other[1]), int(other[2])
        if first <= 12 and second <= 12 and first != second:
            return None, "date_ambiguous"
    return None, "date_non_iso"


def _vocab(
    contract: Contract, spec: FieldSpec, value: str, mode: Mode
) -> tuple[str | None, list[Issue]]:
    allowed = contract.allowed(spec.name) or []
    if value in allowed:
        return value, []
    pattern = contract.allowed_pattern(spec.name)
    if pattern is not None and pattern.match(value):
        return value, []
    folded = " ".join(value.split()).casefold()
    for option in allowed:
        if option.casefold() == folded:
            detail = f"differs from controlled value {option!r} only by case/spacing; not corrected"
            return None, [make_issue("vocab_variant", mode, spec.name, detail)]
    hint = ""
    if spec.name == "Periodicity" and value.strip().casefold() == "other":
        hint = "; Periodicity requires 'Other: [time basis]'"
    detail = f"{value!r} is not a controlled value{hint}"
    return None, [make_issue("vocab_unknown", mode, spec.name, detail)]


def _typed(
    contract: Contract, spec: FieldSpec, value: str, mode: Mode, date_format: str | None
) -> tuple[Any, list[Issue]]:
    """Type-specific checks for a non-blank value."""
    text = value.strip()
    name = spec.name
    match spec.type:
        case "vocab":
            return _vocab(contract, spec, value, mode)
        case "rule_id":
            if _RULE_ID.match(text):
                return int(text), []
            detail = f"{value!r} is not a positive whole number"
            return None, [make_issue("rule_id_not_positive_integer", mode, name, detail)]
        case "provision_id":
            if _PROVISION_ID.match(text):
                return None, []
            detail = f"{value!r} does not match Country_ShortDocument_P##"
            return None, [make_issue("provision_id_format", mode, name, detail)]
        case "initials":
            if _INITIALS.match(text):
                return None, []
            detail = f"{value!r} is not 2-4 letters"
            return None, [make_issue("initials_format", mode, name, detail)]
        case "iso_date":
            iso, code = classify_date(value, date_format)
            if code == "date_declared_format":
                detail = (
                    f"{value!r} read as {iso} with declared format {date_format!r}; "
                    "raw value preserved, strict exports require YYYY-MM-DD"
                )
                return iso, [make_issue(code, mode, name, detail)]
            if code is not None:
                if code == "date_invalid" and date_format is not None:
                    detail = f"{value!r} is neither ISO nor the declared format {date_format!r}"
                else:
                    detail = f"{value!r} is not an unambiguous ISO YYYY-MM-DD date; not converted"
                return None, [make_issue(code, mode, name, detail)]
            return iso, []
        case "year_or_not_stated":
            if text == "Not stated":
                return text, []
            if _YEAR.match(text):
                return int(text), []
            detail = f"{value!r} is neither a four-digit year nor 'Not stated'"
            return None, [make_issue("year_format", mode, name, detail)]
        case "operative_date":
            if text == "Not stated" or _YEAR.match(text):
                return text, []
            iso, code = classify_date(value, date_format)
            if code is None:
                return iso, []
            if code == "date_declared_format":
                detail = f"{value!r} read as {iso} with declared format {date_format!r}"
                return iso, [make_issue(code, mode, name, detail)]
            detail = f"{value!r} is not YYYY, YYYY-MM-DD or 'Not stated'"
            return None, [make_issue("operative_date_format", mode, name, detail)]
        case "url":
            if _URL.match(text):
                return None, []
            return None, [make_issue("url_format", mode, name, f"{value!r} is not an http(s) URL")]
        case "url_or_not_stated":
            if text == "Not stated" or _URL.match(text):
                return None, []
            detail = f"{value!r} is not an http(s) URL or 'Not stated'"
            return None, [make_issue("url_format", mode, name, detail)]
        case "source_file":
            if text != "N/A" and re.search(r"\s", text):
                detail = "saved filenames use underscores and no spaces"
                return None, [make_issue("source_file_naming", mode, name, detail)]
            return None, []
        case "hours":
            if not _HOURS.match(text):
                detail = f"{value!r} is not a number of hours"
                return None, [make_issue("hours_format", mode, name, detail)]
            if (float(text) * 2) % 1 != 0:
                detail = "not rounded to the nearest 0.5 hour"
                return None, [make_issue("hours_not_half_step", mode, name, detail)]
            return None, []
        case _:
            return None, []


def validate_record(
    kind: Kind,
    fields: dict[str, str | None],
    mode: Mode,
    contract: Contract = CONTRACT,
    date_format: str | None = None,
) -> tuple[list[Issue], dict[str, Any]]:
    """Validate one record. ``fields`` maps every contract field to its raw value.

    A value of ``None`` means the column is absent from the source file.
    ``date_format`` declares how a legacy sheet writes dates; it is refused in
    strict mode, where only YYYY-MM-DD is accepted.
    Returns (issues, normalized). Raw values are never altered.
    """
    if date_format is not None:
        if mode == "strict":
            raise ValueError("strict validation accepts only YYYY-MM-DD dates")
        validate_date_format(date_format)
    issues: list[Issue] = []
    normalized: dict[str, Any] = {}
    for spec in contract.fields(kind):
        value = fields.get(spec.name)
        if is_blank(value):
            if spec.level == "mandatory":
                severity: Severity
                if mode == "strict" or spec.legacy_blank == "quarantine":
                    severity = "error"
                else:
                    severity = "warning"
                detail = "column absent" if value is None else "blank"
                issues.append(Issue("mandatory_blank", severity, spec.name, detail))
            continue
        assert value is not None
        if is_formula_like(value):
            detail = "starts like a spreadsheet expression; preserved unchanged"
            issues.append(make_issue("formula_like", mode, spec.name, detail))
        elif is_signed_numeric(value):
            detail = "signed numeric quantity; preserved unchanged (spreadsheets may reformat it)"
            issues.append(make_issue("signed_numeric_value", mode, spec.name, detail))
        if spec.type == "evidence":
            signals = encoding_loss_signals(value)
            if signals:
                found = ", ".join(
                    f"{count} {name.replace('_', ' ')}" for name, count in signals.items()
                )
                detail = (
                    f"possible character loss before import ({found}); preserved exactly, "
                    "not reconstructed; compare with the archived source"
                )
                issues.append(
                    make_issue("possible_evidence_encoding_loss", mode, spec.name, detail)
                )
        if not unicodedata.is_normalized("NFC", value):
            detail = "not in Unicode NFC form; preserved unchanged"
            issues.append(make_issue("unicode_not_nfc", mode, spec.name, detail))
        if spec.type not in ("evidence", "vocab") and value != value.strip():
            detail = "leading or trailing whitespace; preserved unchanged"
            issues.append(make_issue("surrounding_whitespace", mode, spec.name, detail))
        typed, typed_issues = _typed(contract, spec, value, mode, date_format)
        issues.extend(typed_issues)
        if typed is not None:
            normalized[spec.name] = typed

    if kind is Kind.RULE_REGISTER:
        issues.extend(_rule_register_rules(fields, normalized, mode))
    elif kind is Kind.SEARCH_LOG:
        issues.extend(_search_log_rules(contract, fields, normalized, mode))
    return issues, normalized


def _rule_register_rules(
    fields: dict[str, str | None], normalized: dict[str, Any], mode: Mode
) -> list[Issue]:
    issues: list[Issue] = []
    source_file = (fields.get("Source File") or "").strip()
    location = fields.get("Source Location") or ""
    if source_file.lower().endswith(".pdf") and not _PDF_PAGE.search(location):
        detail = "PDF source requires the PDF viewer page ('PDF p. N') in Source Location"
        issues.append(make_issue("pdf_page_missing", mode, "Source Location", detail))

    plain = fields.get("Plain-Language Rule Description") or ""
    if ADDITIONAL_INFO in plain.casefold():
        detail = "implementation information is identified as missing; not inferred"
        field = "Plain-Language Rule Description"
        issues.append(make_issue("additional_info_needed", mode, field, detail))
    for name, value in fields.items():
        if name in ("Plain-Language Rule Description", "Exact Original-Language Evidence"):
            continue
        if value and ADDITIONAL_INFO in value.casefold():
            detail = (
                "'Additional information needed:' belongs only in Plain-Language Rule Description"
            )
            issues.append(make_issue("additional_info_misplaced", mode, name, detail))

    if normalized.get("Review Flag") == "Clear":
        for name, value in fields.items():
            if value is not None and value.strip() == "Unclear":
                detail = f"{name} is Unclear but Review Flag is Clear"
                issues.append(make_issue("unclear_without_needs_review", mode, name, detail))
    return issues


def _search_log_rules(
    contract: Contract,
    fields: dict[str, str | None],
    normalized: dict[str, Any],
    mode: Mode,
) -> list[Issue]:
    issues: list[Issue] = []
    rules = contract.conditional_rules(Kind.SEARCH_LOG)
    status = normalized.get("Country Search Status")
    if status in rules["discovery_fields_required_when_status_in"]:
        for name in rules["discovery_fields"]:
            if is_blank(fields.get(name)):
                detail = f"required when Country Search Status is {status}"
                issues.append(make_issue("conditional_blank", mode, name, detail))
        for name in rules["publication_provenance_fields"]:
            if is_blank(fields.get(name)):
                detail = (
                    f"blank while Country Search Status is {status}. Optional for legacy "
                    "staging; publication needs discovery provenance, and how API-generated "
                    "discovery provenance is recorded is an open decision. No link is inferred."
                )
                issues.append(make_issue("discovery_provenance_unresolved", mode, name, detail))
        for name in rules["completed_status_requires_yes"]:
            if normalized.get(name) != "Yes":
                detail = f"{status} requires {name} = Yes"
                issues.append(make_issue("completion_predicate_unmet", mode, name, detail))

    flag = normalized.get("Important Unresolved Source Issue")
    issue_type = normalized.get("Unresolved Source Issue Type")
    notes = (fields.get("Unresolved Source Issue Notes") or "").strip()
    if flag == "No":
        if issue_type not in (None, "None") or (notes and notes != "None"):
            detail = "no important issue recorded, so issue type and notes should be None"
            issues.append(make_issue("issue_flag_inconsistent", mode, None, detail))
    elif flag == "Yes" and (issue_type == "None" or notes in ("", "None")):
        detail = "an important issue requires a type other than None and explanatory notes"
        issues.append(make_issue("issue_flag_inconsistent", mode, None, detail))
    return issues


def _id_key(value: str | None) -> str:
    return "" if value is None else value.strip()


def apply_batch_checks(records: list[dict[str, Any]], mode: Mode) -> None:
    """Rule ID collisions and country spelling variants across the whole batch."""
    by_sheet: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    sheets_by_id: dict[str, set[str]] = defaultdict(set)
    for record in records:
        if record["kind"] != Kind.RULE_REGISTER.value or record["fields"] is None:
            continue
        rule_id = _id_key(record["fields"].get("Rule ID"))
        if not rule_id:
            continue
        by_sheet[(record["sheet"], rule_id)].append(record)
        sheets_by_id[rule_id].add(record["sheet"])

    for (sheet, rule_id), group in by_sheet.items():
        if len(group) > 1:
            detail = f"Rule ID {rule_id!r} occurs {len(group)} times in sheet {sheet!r}"
            for record in group:
                issue = make_issue("rule_id_duplicate_in_sheet", mode, "Rule ID", detail)
                record["issues"].append(issue.to_json())
        sheets = sorted(sheets_by_id[rule_id])
        if len(sheets) > 1:
            detail = f"Rule ID {rule_id!r} also used in sheets {sheets}; never merge by Rule ID"
            for record in group:
                issue = make_issue("rule_id_cross_sheet_collision", mode, "Rule ID", detail)
                record["issues"].append(issue.to_json())

    spellings: dict[str, set[str]] = defaultdict(set)
    for record in records:
        if record["fields"] is None:
            continue
        country = record["fields"].get("Country")
        if not is_blank(country):
            assert country is not None
            spellings[" ".join(country.split()).casefold()].add(country)
    for record in records:
        if record["fields"] is None:
            continue
        country = record["fields"].get("Country")
        if is_blank(country):
            continue
        assert country is not None
        variants = spellings[" ".join(country.split()).casefold()]
        if len(variants) > 1:
            detail = f"country spelled {sorted(variants)} across the batch; not unified"
            issue = make_issue("country_name_variant", mode, "Country", detail)
            record["issues"].append(issue.to_json())

    for record in records:
        errors = any(issue["severity"] == "error" for issue in record["issues"])
        record["disposition"] = "quarantined" if errors else "staged"
