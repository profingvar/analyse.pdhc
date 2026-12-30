"""Clinical Notes never leave through analyse.pdhc (T-0022, Neon finding 1).

A Clinical Note is free text about a named patient, written for care. cdr.pdhc
and gateway.pdhc hold notes back first; this is the third, independent layer,
so it assumes neither of them did.

FAILS CLOSED: any ONE marker is enough, in any letter case, under any code
system, anywhere in the row. A note that lost its concept coding is still
dropped, and so is a row whose shape is not known here (a flat canonical row,
an openEHR composition). This is a privacy guard, not a definition of a note.

Never log a dropped row: its text is about a patient.
"""
from __future__ import annotations

import re
from typing import Any

CONCEPT_GUID = "00000000-0000-4000-8000-00000000c101"
LOINC_CODE = "34109-9"
CATEGORY_CODE = "clinical-note"
MARKERS = frozenset({CONCEPT_GUID, LOINC_CODE, CATEGORY_CODE})

#: What may stand between a code system and its code: `system|code`,
#: `urn:pdhc:concept/code`, `urn:pdhc:concept:code`.
_SEPARATORS = re.compile(r"[|/:#]")


def _is_marker(value: str) -> bool:
    value = value.strip().lower()
    if value in MARKERS:
        return True
    # Prose that happens to end in a marker is not a code.
    if re.search(r"\s", value):
        return False
    return _SEPARATORS.split(value.rstrip("/"))[-1] in MARKERS


def may_be_clinical_note(row: Any) -> bool:
    """True if any string in ``row`` is a Clinical Note marker."""
    todo = [row]
    while todo:
        item = todo.pop()
        if isinstance(item, str):
            if _is_marker(item):
                return True
        elif isinstance(item, dict):
            todo.extend(item.values())
        elif isinstance(item, (list, tuple)):
            todo.extend(item)
    return False
