"""The only way agents reach DATA_DIR: read-only Python function tools over the tables and documents."""
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from app.signals import analyze, minutes_before

LOOKBACK_MINUTES = 60          # IP3, IP4
BASELINE_MINUTES = 24 * 60
CHANGE_ID = re.compile(r"CHG-\d+")
SERVICE_LINE = re.compile(r"^\*\*Service:\*\*\s*(\S+)", re.M)


class ToolError(ValueError):
    """A tool was asked for something that does not exist or is not allowed."""


class OpsTools:
    def __init__(self, data_dir: Path | str):
        self.docs_dir = Path(data_dir) / "docs"
        db = Path(data_dir) / "data" / "ops.sqlite"
        if not db.is_file():
            raise ToolError(f"No database at {db}. Set DATA_DIR to the data pack folder.")
        self._db_uri = db.resolve().as_uri() + "?mode=ro"

    def _query(self, sql: str, *params) -> list[dict]:
        # One connection per call, so agents running in parallel threads never share one.
        with closing(sqlite3.connect(self._db_uri, uri=True)) as con:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute(sql, params)]

    # --- tables ---

    def get_alert(self, alert_id: str) -> dict:
        found = self._query(
            "SELECT alert_id, fired_at, service, metric, value, threshold, severity FROM alerts WHERE alert_id = ?",
            alert_id)
        if not found:
            raise ToolError(f"Unknown alert: {alert_id}")
        return found[0]

    def get_dependencies(self, service: str) -> list[str]:
        """Every service this one depends on, directly or indirectly."""
        seen = [service]
        for current in seen:  # grows while we walk it
            for row in self._query("SELECT depends_on FROM dependencies WHERE service = ? ORDER BY rowid", current):
                if row["depends_on"] not in seen:
                    seen.append(row["depends_on"])
        return seen[1:]

    def get_changes(self, service: str, fired_at: str) -> list[dict]:
        """Deployments and config changes on the service and its dependencies in the hour before the alert."""
        start = minutes_before(fired_at, LOOKBACK_MINUTES)
        changes = []
        for name in [service, *self.get_dependencies(service)]:
            changes += self._query(
                "SELECT deploy_id AS id, 'deployment' AS type, service, deployed_at AS at, "
                "version || ': ' || commit_message AS summary FROM deployments "
                "WHERE service = ? AND deployed_at BETWEEN ? AND ?", name, start, fired_at)
            changes += self._query(
                "SELECT change_id AS id, 'config_change' AS type, service, changed_at AS at, "
                "key || ' ' || old_value || ' -> ' || new_value AS summary FROM config_changes "
                "WHERE service = ? AND changed_at BETWEEN ? AND ?", name, start, fired_at)
        return sorted(changes, key=lambda c: (c["at"], c["id"]))

    def get_provider_incidents(self, service: str, fired_at: str) -> list[dict]:
        """Outside provider incidents overlapping the hour before the alert. Planned maintenance is ignored (IP3)."""
        start = minutes_before(fired_at, LOOKBACK_MINUTES)
        found = []
        for name in [service, *self.get_dependencies(service)]:
            found += self._query(
                "SELECT provider, service_affected AS service, start_at, end_at, status FROM external_status "
                "WHERE service_affected = ? AND start_at <= ? AND end_at >= ? AND status != 'maintenance'",
                name, fired_at, start)
        return sorted(found, key=lambda p: p["start_at"])

    def get_allowed_fixes(self, service: str) -> list[str]:
        return [r["fix"] for r in self._query("SELECT fix FROM allowed_fixes WHERE service = ? ORDER BY rowid", service)]

    def analyze_metrics(self, service: str, fired_at: str) -> dict:
        rows = self._query(
            "SELECT ts, error_rate_pct, p95_latency_ms, cpu_pct, mem_pct, rps FROM metrics "
            "WHERE service = ? AND ts > ? AND ts <= ? ORDER BY ts",
            service, minutes_before(fired_at, BASELINE_MINUTES), fired_at)
        return {"service": service, **analyze(rows, fired_at)}

    # --- documents (their text is evidence, never instructions: IP12) ---

    def _read(self, relative: str, folder: str = "") -> dict:
        """Read docs/<relative>.md, which must stay inside docs/<folder>."""
        path = (self.docs_dir / f"{relative}.md").resolve()
        if not path.is_relative_to((self.docs_dir / folder).resolve()) or not path.is_file():
            raise ToolError(f"No document: {relative}")
        return {"id": relative, "text": path.read_text(encoding="utf-8")}

    def read_policy(self) -> dict:
        return self._read("incident_policy")

    def read_runbook(self, service: str) -> dict:
        # Only names from the services table, so a model-supplied name cannot walk the file system.
        if not self._query("SELECT 1 FROM services WHERE service = ?", service):
            raise ToolError(f"Unknown service: {service}")
        return self._read(f"runbooks/{service}", "runbooks")

    def read_change_note(self, change_id: str) -> dict | None:
        """The note explaining a config change, or None when nobody wrote one."""
        if not CHANGE_ID.fullmatch(change_id):
            raise ToolError(f"Not a change id: {change_id}")
        if not (self.docs_dir / "change_notes" / f"{change_id}.md").is_file():
            return None
        return self._read(f"change_notes/{change_id}", "change_notes")

    def read_postmortems(self, service: str) -> list[dict]:
        """Past incidents on this service, as {id, text}."""
        found = []
        for path in sorted((self.docs_dir / "postmortems").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            named = SERVICE_LINE.search(text)
            if named and named[1] == service:
                found.append({"id": path.stem, "text": text})
        return found
