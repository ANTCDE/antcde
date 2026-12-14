"""Tables, columns and records."""

import base64
import csv
import hashlib
import io
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from antcde.api.client import AntClient, items
from antcde.core.errors import ApiError

# Column types ANT accepts on create (app/Utils/ColumnType.php minus the deprecated "description").
COLUMN_TYPES = {
    "integer", "text", "text-field", "boolean", "date", "link", "email",
    "dropdown", "document", "float", "sbscode", "table", "uuid",
}


def _one(data: Any) -> Dict[str, Any]:
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        return data["data"]
    return data if isinstance(data, dict) else {}


def project_tables(client: AntClient, project_id: str, license_id: Optional[str] = None) -> List[Dict[str, Any]]:
    return [t for t in items(client.get(f"projects/{project_id}/tables", license_id=license_id, project_id=project_id))
            if isinstance(t, dict)]


def license_tables(client: AntClient, license_id: str) -> List[Dict[str, Any]]:
    return [t for t in items(client.get(f"licenses/{license_id}/tables", license_id=license_id))
            if isinstance(t, dict)]


def tables(client: AntClient, license_id: Optional[str], project_id: Optional[str]) -> List[Dict[str, Any]]:
    """Tables of the project, or of the license when there is no project (license-level apps)."""
    if project_id:
        return project_tables(client, project_id, license_id)
    return license_tables(client, license_id)


def create_table(client: AntClient, name: str, license_id: str, project_id: Optional[str]) -> Dict[str, Any]:
    if project_id:
        body = {"name": name, "project": project_id}
    else:
        body = {"license": license_id, "name": name, "propagate": {"enabled": False, "with_data": False}}
    return _one(client.post("tables", json=body, license_id=license_id, project_id=project_id))


def columns(client: AntClient, table_id: str, license_id: Optional[str] = None) -> List[Dict[str, Any]]:
    return [c for c in items(client.get(f"tables/{table_id}/columns", license_id=license_id)) if isinstance(c, dict)]


def create_column(client: AntClient, table_id: str, column: Dict[str, Any],
                  license_id: Optional[str] = None) -> Dict[str, Any]:
    body = {
        "name": column["name"],
        "type": column["type"],
        "table": table_id,
        "required": bool(column.get("required", False)),
    }
    for key in ("is_unique", "default_value", "options_value", "order", "hint", "field_name"):
        if column.get(key) is not None:
            body[key] = column[key]
    return _one(client.post("columns", json=body, license_id=license_id))


def delete_column(client: AntClient, column_id: str, license_id: Optional[str] = None) -> None:
    client.delete(f"columns/{column_id}", license_id=license_id)


def query_rows(client: AntClient, table_name: str, project_id: str, *, limit: int = 5000,
               offset: int = 0, license_id: Optional[str] = None) -> Dict[str, Any]:
    """`POST tables/query` (a read) for one table: {"records": [...], "metadata": {...}}."""
    body = {"tables": [{"name": table_name, "project": project_id, "as": "rows", "columns": ["*"],
                        "limit": limit, "offset": offset, "timestamps": False}]}
    data = client.post("tables/query", json=body, license_id=license_id, project_id=project_id)
    return (data or {}).get("rows", {}) or {}


def create_record(client: AntClient, table_id: str, record: Dict[str, Any], **context) -> Any:
    return client.post(f"tables/{table_id}/records", json={"record": record}, **context)


def update_record(client: AntClient, table_id: str, record_id: str, record: Dict[str, Any], **context) -> Any:
    return client.put(f"tables/{table_id}/records/{record_id}", json={"record": record}, **context)


# --- CSV import (records/import) ---
#
# Contract (ant-backend RecordController::import, CsvImporter): {"records":
# base64(CSV)} with column names as the header. Without an `id` column every
# row is inserted. 201 with "Successfully processed N records (x created, ...)";
# from 100 rows the import runs async: 202 with job_status_id (poll GET jobs/{id}:
# queued/processing/completed/failed). A 400 means nothing was imported. Values:
# booleans true/false (or 1/0), dates YYYY-MM-DD[ HH:MM[:SS]], dropdowns one of
# the column's options.

MAX_CHUNK_BYTES = 5 * 1024 * 1024
JOB_TIMEOUT_SECONDS = 600
JOB_POLL_SECONDS = 2


def csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def to_csv(rows: List[Dict[str, Any]], columns: List[str]) -> str:
    """CSV with a header of column names; never an `id` column, never blank lines."""
    columns = [c for c in columns if c != "id"]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([csv_value(row.get(c)) for c in columns])
    return out.getvalue()


def csv_chunks(rows: List[Dict[str, Any]], columns: List[str],
               max_bytes: Optional[int] = None) -> List[Tuple[List[Dict[str, Any]], str]]:
    """Split rows so each CSV (header included) stays within max_bytes."""
    limit = max_bytes or MAX_CHUNK_BYTES
    header_bytes = len(to_csv([], columns).encode("utf-8"))
    chunks, current, size = [], [], header_bytes
    for row in rows:
        row_bytes = len(to_csv([row], columns).encode("utf-8")) - header_bytes
        if current and size + row_bytes > limit:
            chunks.append((current, to_csv(current, columns)))
            current, size = [], header_bytes
        current.append(row)
        size += row_bytes
    if current:
        chunks.append((current, to_csv(current, columns)))
    return chunks


_COUNTS = re.compile(r"(\d+) (created|updated|skipped)")
_TOTAL = re.compile(r"processed (\d+) records")


def _counts(message: str) -> Dict[str, int]:
    counts = {kind: int(n) for n, kind in _COUNTS.findall(message or "")}
    total = _TOTAL.search(message or "")
    if total:
        counts["total"] = int(total.group(1))
    return counts


def wait_for_job(client: AntClient, job_id: str, timeout: float = JOB_TIMEOUT_SECONDS) -> Dict[str, Any]:
    """Poll GET jobs/{id} until completed or failed. Raises on failure or timeout."""
    waited = 0.0
    while True:
        job = _one(client.get(f"jobs/{job_id}"))
        status = job.get("status")
        if status == "completed":
            return job
        if status == "failed":
            raise ApiError(f"Import job {job_id} failed: {job.get('message') or 'no message'}",
                           code="import_failed", details={"job": job})
        if waited >= timeout:
            raise ApiError(f"Import job {job_id} still {status} after {int(timeout)} s", code="import_timeout",
                           hint=f"check later: antcde api GET jobs/{job_id}", details={"job": job})
        client.sleep(JOB_POLL_SECONDS)
        waited += JOB_POLL_SECONDS


def import_csv(client: AntClient, table_id: str, rows: List[Dict[str, Any]], columns: List[str], *,
               license_id: Optional[str] = None, project_id: Optional[str] = None, wait: bool = True,
               max_bytes: Optional[int] = None) -> Dict[str, Any]:
    """Insert rows via records/import in byte-bounded chunks; returns per-chunk results and totals."""
    results = []
    for chunk_rows, text in csv_chunks(rows, columns, max_bytes):
        data = text.encode("utf-8")
        response = client.request(
            "POST", f"tables/{table_id}/records/import",
            json={"records": base64.b64encode(data).decode("ascii")},
            license_id=license_id, project_id=project_id,
            describe={"records": {"rows": len(chunk_rows), "columns": [c for c in columns if c != "id"],
                                  "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}},
        )
        result: Dict[str, Any] = {"rows": len(chunk_rows)}
        if response.dry_run:
            result["dryRun"] = True
        elif response.status == 202:
            body = _one(response.data)
            job_id = body.get("job_status_id")
            result.update({"async": True, "jobId": job_id})
            if wait and job_id:
                job = wait_for_job(client, job_id)
                result.update({"status": "completed", "message": job.get("message")})
                result.update(_counts(job.get("message") or ""))
        else:
            body = _one(response.data)
            result.update({"message": body.get("message"), **_counts(body.get("message") or "")})
            if body.get("warnings"):
                result["warnings"] = body["warnings"]
        results.append(result)
    totals = {key: sum(r.get(key, 0) for r in results) for key in ("rows", "created", "updated", "skipped")}
    return {**totals, "chunks": results}
