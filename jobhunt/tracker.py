"""Excel application tracker (data/job_applications.xlsx).

jobs.json stays the source of truth. The workbook is regenerated on every change, and edits you make
in Excel (status, applied date, notes, ...) or rows you add for applications made elsewhere are read
back automatically the next time the app loads jobs. Rows are never deleted from the tracker; set the
status to "archived" instead.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .config import TRACKER_FILE

STATUSES = ["found", "shortlisted", "applied", "interviewing", "offer", "rejected", "archived"]

# (header, job field, width, editable in Excel)
COLUMNS = [
    ("Job ID", "id", 10, False),
    ("Company", "company", 22, True),
    ("Job Function", "job_function", 32, True),
    ("Location", "location", 22, True),
    ("Status", "status", 13, True),
    ("Applied Date", "applied_date", 13, True),
    ("Decision Reason", "decision_reason", 45, True),
    ("Fit Score", "fit_score", 9, False),
    ("Tailored Resume", "resume_path", 60, False),
    ("Motivation Letter", "letter_path", 60, False),
    ("Job URL", "url", 45, True),
    ("Saved Date", "saved_at", 12, False),
    ("Notes", "notes", 45, True),
]
STATUS_COLORS = {
    "shortlisted": "FFF2CC",
    "applied": "DDEBF7",
    "interviewing": "E2D9F3",
    "offer": "C6EFCE",
    "rejected": "F4CCCC",
    "archived": "EDEDED",
}


def _as_date(v: Any) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str) and v.strip():
        try:
            return date.fromisoformat(v.strip()[:10])
        except ValueError:
            return None
    return None


def export(jobs: list[dict[str, Any]]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Applications"
    ws.append([c[0] for c in COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="305496")
        cell.alignment = Alignment(vertical="center")
    for idx, (_, _, width, _) in enumerate(COLUMNS, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    for row, job in enumerate(jobs, 2):
        for col, (_, field, _, _) in enumerate(COLUMNS, 1):
            v = job.get(field)
            if field == "job_function":
                v = v or job.get("title")
            cell = ws.cell(row=row, column=col)
            if field in ("applied_date", "saved_at"):
                d = _as_date(v)
                cell.value = d
                cell.number_format = "yyyy-mm-dd"
            elif field in ("resume_path", "letter_path") and v:
                cell.value = v
                cell.hyperlink = f"file://{v}"
                cell.style = "Hyperlink"
            elif field == "url" and v:
                cell.value = v
                cell.hyperlink = v
                cell.style = "Hyperlink"
            else:
                cell.value = v

    last = max(len(jobs) + 1, 2)
    ref = f"A1:{get_column_letter(len(COLUMNS))}{last}"
    ws.auto_filter.ref = ref
    ws.freeze_panes = "B2"

    status_col = get_column_letter([c[1] for c in COLUMNS].index("status") + 1)
    dv = DataValidation(type="list", formula1=f'"{",".join(STATUSES)}"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"{status_col}2:{status_col}1000")
    full_rows = f"A2:{get_column_letter(len(COLUMNS))}1000"
    for status, color in STATUS_COLORS.items():
        ws.conditional_formatting.add(
            full_rows,
            FormulaRule(formula=[f'${status_col}2="{status}"'], fill=PatternFill("solid", fgColor=color)),
        )

    summary = wb.create_sheet("Summary")
    summary.append(["Status", "Count"])
    for cell in summary[1]:
        cell.font = Font(bold=True)
    for s in STATUSES:
        summary.append([s, f'=COUNTIF(Applications!{status_col}:{status_col},"{s}")'])
    summary.append(["total", "=COUNTA(Applications!A:A)-1"])
    summary.column_dimensions["A"].width = 16

    TRACKER_FILE.parent.mkdir(parents=True, exist_ok=True)
    wb.save(TRACKER_FILE)


def import_edits(jobs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """Merge user edits from the workbook into jobs. Returns (jobs, changed)."""
    if not TRACKER_FILE.exists():
        return jobs, False
    ws = load_workbook(TRACKER_FILE, data_only=True)["Applications"]
    rows = ws.iter_rows(values_only=True)
    header = [str(h).strip() if h else "" for h in next(rows, [])]
    col_of = {h: i for i, h in enumerate(header)}
    by_id = {j["id"]: j for j in jobs}
    changed = False

    for values in rows:
        get = lambda h, values=values: values[col_of[h]] if h in col_of and col_of[h] < len(values) else None  # noqa: E731
        if not any(values):
            continue
        job_id = str(get("Job ID") or "").strip()
        edits: dict[str, Any] = {}
        for h, field, _, editable in COLUMNS:
            if not editable:
                continue
            v = get(h)
            if field == "applied_date":
                d = _as_date(v)
                v = d.isoformat() if d else None
            elif field == "status" and isinstance(v, str):
                v = v.strip().lower()
            elif isinstance(v, str):
                v = v.strip() or None
            edits[field] = v

        if job_id and job_id in by_id:
            job = by_id[job_id]
            for field, v in edits.items():
                if field == "job_function" and v == job.get("title") and not job.get("job_function"):
                    continue  # column showed the title as a fallback; not a real edit
                if (job.get(field) or None) != v:
                    job[field] = v
                    changed = True
        elif not job_id and edits.get("company"):
            # A row the user added by hand for an application made outside the system.
            new = {k: v for k, v in edits.items() if v}
            new.update(
                id=uuid.uuid4().hex[:8],
                title=new.get("job_function", ""),
                source="manual (Excel)",
                saved_at=datetime.now(UTC).isoformat(timespec="seconds"),
            )
            new.setdefault("status", "applied" if new.get("applied_date") else "found")
            jobs.append(new)
            by_id[new["id"]] = new
            changed = True

    for job in jobs:
        if job.get("status") == "applied" and not job.get("applied_date"):
            job["applied_date"] = date.today().isoformat()
            changed = True
    return jobs, changed
