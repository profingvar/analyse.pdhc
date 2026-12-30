"""analysis_run — a completed question-form or expert run, kept for export (Phase 4, F13).

An export is of a run the person has already SEEN, never a fresh query: the
CSV, the receipt and the chart must carry exactly the figures that were on
the page. So the answer is kept here, keyed by an unguessable ``run_id`` and
tied to the SSO ``user_guid`` that asked it.

What is stored is the coordinator's FINALISED result — after disclosure
control at every node and again over the merged figures. It holds aggregate
statistics, ``<k`` markers, notes and provenance; it never holds a patient
GUID, a pseudonym, a federation token or a row. Rows are kept for
``RUN_EXPORT_TTL_HOURS`` and pruned on the next write after that.

Columns:
  - ``run_id``          24 random letters, the only handle an export URL
    carries.
  - ``owner_user_guid`` SSO user_guid of the person who ran it. Only they may
    export it (same rule as viewing it: the page was rendered for them).
  - ``created_at``      UTC; the receipt's timestamp.
  - ``mode``            'live' | 'synthetic', carried into every export.
  - ``spec_hash``       the canonical spec hash (also in ``analyse_audit``).
  - ``spec_json``       the canonical spec.
  - ``result_json``     ``RunResult.to_json()`` — aggregates only.
"""
from datetime import datetime, timedelta, timezone
import secrets
import string

from app.extensions import db, JSONB

#: How long a run can be exported after it was shown.
RUN_EXPORT_TTL_HOURS = 24


#: Letters only, 24 of them: about 112 bits. No digits, so a run id shown on
#: a page can never be mistaken for — or match a search for — a figure.
RUN_ID_ALPHABET = string.ascii_lowercase
RUN_ID_LENGTH = 24


def new_run_id() -> str:
    return "".join(secrets.choice(RUN_ID_ALPHABET)
                   for _ in range(RUN_ID_LENGTH))


def valid_run_id(value: str) -> bool:
    return (isinstance(value, str) and len(value) == RUN_ID_LENGTH
            and all(c in RUN_ID_ALPHABET for c in value))


def _now():
    return datetime.now(timezone.utc)


class AnalysisRun(db.Model):
    __tablename__ = "analysis_run"

    run_id = db.Column(db.String(32), primary_key=True, default=new_run_id)
    created_at = db.Column(db.DateTime(timezone=True), default=_now,
                           nullable=False, index=True)
    owner_user_guid = db.Column(db.String(128), nullable=True, index=True)
    mode = db.Column(db.String(16), nullable=False)
    spec_hash = db.Column(db.String(80), nullable=False, index=True)
    spec_json = db.Column(JSONB, nullable=False)
    result_json = db.Column(JSONB, nullable=False)

    def expired(self, now: datetime | None = None) -> bool:
        now = now or _now()
        created = self.created_at
        if created.tzinfo is None:            # SQLite drops the zone
            created = created.replace(tzinfo=timezone.utc)
        return now - created > timedelta(hours=RUN_EXPORT_TTL_HOURS)
