"""The node's read client (#648, repointed by #823).

The node reads through the PLATFORM READ SERVICE and never the store. That is
a rule from the brief and it is also the only way consent and spärr get
applied: the gates live on the read path, so a node that went around them
would be fast, correct-looking and unlawful.

Two headers carry what cdr needs, both shipped in cdr #664:

    X-Access-Purpose          the spec's purpose, from the platform enum
    X-Research-Project-Guids  required when the purpose is research

Before #664, a service-key caller passed the consent gate untouched, because
"a machine identity has no role to derive a purpose from". A node has one —
it is in the spec — so it declares it and is filtered like any other reader.

## #823: this client used to call an endpoint that does not exist

``read_observations`` POSTed to ``/api/v1/observations/search``. **No CDR
serves it** — 404 on cdr2 and cdr3, measured 2026-10-13, and absent from
cdr.pdhc's tree as well as from the deployed url_map. No node is deployed
(``ANALYSE_ROLE=coordinator``), so the read path had never executed against a
real CDR, and every test of it mocked the reader: 579 tests passed over a
request that 404s in production.

The bulk read a CDR actually serves is ``GET /api/v1/fhir/Observation``, and
it already answers everything the node needs. Four details of it are load
bearing, each measured rather than assumed:

* **``patient`` is honoured and exact, and takes an ALLOWLIST — since
  2026-10-15.** It did not. #701's ``fhir_read._requested_patients`` was in
  cdr.pdhc's tree and deployed nowhere: measured 2026-10-14,
  ``patient=<a>,<b>`` returned ZERO rows on cdr1 and cdr2, because the
  deployed version matched the whole comma string as one guid. 200 with an
  empty Bundle — and an empty answer from a federation member is
  indistinguishable from "this CDR holds none of your cohort", which is why
  the first #823 fix read nothing from every production CDR and looked
  plausible doing it.

  #826 deployed the allowlist to **all four endpoints this client can reach**
  — cdr1, cdr2, cdr3 and cdr_6 — each verified by reading the returned
  SUBJECTS back. cdr_6 needed its own patch: it is a different codebase, and
  patching three while leaving it single-valued would have put the defect on
  exactly one member of the federation, which is worse than having it on all
  three because the pooled figure would still look reasonable.

  The batch size is 100, not the 500 the CDRs advertise, and that is a
  gunicorn limit rather than a choice — see ``PATIENTS_PER_REQUEST`` below.

  Narrowing server-side is still not merely an optimisation: the node excludes
  spärr-blocked patients BEFORE it reads, and that ordering is the security
  argument, so the CDR must never be asked for rows it would then hand back.
  The allowlist is what lets the node narrow without widening.
* **``code`` is matched against the stored canonical, and the two spellings
  are not interchangeable.** ``code=<system>|<guid>`` becomes an indexed
  equality against ``urn:pdhc:concept/<guid>``; a bare ``code=<guid>``
  becomes ``LIKE '%/<guid>'``, which also matches but forces a sequential
  scan; and ``code=urn:pdhc:concept/<guid>`` — the obvious thing to send —
  matches NOTHING, because it is read as a bare code and becomes
  ``LIKE '%/urn:pdhc:concept/<guid>'``. That asymmetry cost a wrong
  conclusion during #823 and is why this module sends the piped form.
* **An unknown query parameter is silently ignored** — ``totally-made-up=xyz``
  returns a full unfiltered page, measured on both CDRs. A typo therefore
  narrows nothing and reads everything, with no error, and *a count cannot
  tell you*: with ``_count=50`` an honoured filter and an ignored one both
  return 50 rows. That is how the comma finding above was nearly missed. So
  every narrowing this client asks for is RE-CHECKED on the way back (see
  ``_rows``): a row for a patient other than the one requested means the
  filter did not happen, and that is raised rather than filtered away.
  Reading rows for a patient the node excluded is the failure this ordering
  exists to prevent, and it must not be discoverable only by its absence.
* **``Bundle.total`` is the PAGE SIZE, not the match count** (``_count=500``
  yields ``total=500``), ``_summary=count`` returns 100 full resources
  instead of a count, and there is no offset parameter at all. So there is no
  way to page and no trustworthy way to ask how many matched. This client
  therefore asks for cdr's ceiling and treats a full page as a TRUNCATED
  read — ``ReadError``, not a silently short answer. A statistic computed
  over an unknown fraction of a cohort is worse than no statistic.

What this endpoint cannot give: ``meta.author_org``. cdr #665 stores
``author_org_guid`` on ``clinical_context``, which is not part of the
Observation's ``raw_json``, so it is not in the Bundle. The DECLARED
``performer[].identifier.value`` is mapped in its place and is exactly that —
declared by the submitter, not attested — so ``completeness``'s
``by_author_org`` must be read as "who the submitter said", and a row without
a performer stays absent rather than being filled in.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from dataclasses import dataclass
from typing import Any, Iterable

import requests

from app.analyse.clinical_note import may_be_clinical_note

DEFAULT_TIMEOUT = 30.0

#: How many patients this client asks about at once.
#:
#: Was ONE until 2026-10-15, because the deployed CDRs honoured a single
#: `patient` guid and returned ZERO ROWS for a comma-separated list. #826
#: deployed `_requested_patients` to cdr1, cdr2, cdr3 AND cdr_6 — all four
#: endpoints analyse can reach — and each was verified by reading the
#: returned SUBJECTS back, never by counting rows. (A count cannot see this
#: bug: with `_count` at the cap an honoured filter and a silently ignored
#: one return the same number.)
#:
#: ONE HUNDRED, not the 500 the CDRs advertise, and the difference is
#: measured rather than cautious. All four CDRs run gunicorn with the
#: default `limit_request_line = 4094`, and a guid plus its separator is 37
#: bytes. Bisected against cdr1 on 2026-10-15:
#:
#:     n=105  -> 200
#:     n=110  -> 400  "Request Line is too large"   (gunicorn, HTML body)
#:
#: So the CDRs' own `MAX_PATIENT_ALLOWLIST = 500` is unreachable and its
#: "batch a larger cohort" message is dead code — gunicorn refuses the
#: request before Flask sees it (#831). 100 guids is ~3.8 KB, which also
#: fits nginx's default 8 KB header buffer: #830 will repoint these reads
#: from `host.docker.internal` to the public subdomains, and that puts the
#: reverse proxy's limit in the path too.
#:
#: Raising this is a measurement, not a judgement. Bisect against a real
#: CDR and read the subjects back; do not raise it on the evidence of
#: cdr.pdhc's source, which is the mistake #826 documents.
PATIENTS_PER_REQUEST = 100

#: Concurrent reads against one CDR. Bounded, because an unbounded pool
#: against a sibling is a denial of service with extra steps.
MAX_CONCURRENCY = 8

#: cdr's `_count` ceiling (`min(int(request.args.get("_count", 100)), 30000)`).
#: Asked for in full because there is no offset parameter to page with.
MAX_COUNT = 30000

#: The system half of the piped `code` form. cdr stores
#: `urn:pdhc:concept/<guid>` and `_filter_by_code` rebuilds exactly that from
#: `<system>|<code>`, so this is an indexed equality rather than a LIKE scan.
#: Measured 2026-10-13 across cdr1/cdr2/cdr3 (1,942 + 19,490 + 19,509 rows
#: with a canonical): 100% in this spelling, zero in the legacy
#: `https://plan.pdhc.se/api/v1/concepts/<guid>` form, so equality loses
#: nothing. If a legacy row ever appears, the bare-guid LIKE form matches
#: both and is the fallback — at the cost of the sequential scan.
CONCEPT_SYSTEM = "urn:pdhc:concept"

#: Systems whose `code` is a PDHC concept guid, for reading the concept back
#: out of a returned resource. Both spellings are accepted on the way in
#: (gateway dual-emits during the #294 alias window).
_CONCEPT_SYSTEMS = (CONCEPT_SYSTEM, "https://plan.pdhc.se/api/v1/concepts")


#: cdr.pdhc's tag for the patient's care unit.
PATIENT_ORG_TAG = "urn:pdhc:patient-org-guid"


class ReadError(RuntimeError):
    pass


class TruncatedRead(ReadError):
    """The CDR filled its maximum page, so this answer is incomplete.

    A subclass rather than a flag because of what the caller can DO about it:
    a batch of patients can be split and re-read, and a single patient cannot.
    So `read_observations` recovers from this by subdividing, and only lets it
    escape when one patient alone fills the page — at which point the read is
    genuinely unanswerable and refusing is the honest outcome.

    Measured 2026-10-15, which is why this exists: cdr2 returns ~650 rows per
    patient with no concept filter, so a 46-patient batch reaches MAX_COUNT.
    Batching the cohort (#826) moved the row budget from per-patient to
    per-batch, and without this the change would have turned a working
    cohort read into a hard failure at around 46 patients.
    """


class ConsentUnavailable(ReadError):
    """The consent filter could not answer. Reads fail CLOSED."""


@dataclass
class NodeReader:
    base_url: str
    service_key: str
    source_service: str = "analyse.pdhc"
    timeout: float = DEFAULT_TIMEOUT

    def _headers(self, *, purpose: str,
                 research_projects: Iterable[str] = ()) -> dict[str, str]:
        h = {
            "Accept": "application/json",
            "X-Service-Key": self.service_key,
            "X-Source-Service": self.source_service,
            # cdr #664: declare the purpose so the consent join runs. Without
            # this header the CDR passes machine callers through unfiltered,
            # which for an analysis node would mean reading data the patient
            # objected to.
            "X-Access-Purpose": purpose,
        }
        projects = [p for p in research_projects if p]
        if projects:
            h["X-Research-Project-Guids"] = ",".join(projects)
        return h

    def read_observations(self, *, purpose: str, patient_guids: Iterable[str],
                          concepts: Iterable[str] = (),
                          research_projects: Iterable[str] = (),
                          with_clinic: bool = False,
                          ) -> list[dict[str, Any]]:
        """Fetch observations for a cohort, consent-filtered by the CDR.

        One request per (patient batch x concept). The concept loop is a loop
        and not one request because cdr's `code` is single-valued: a repeated
        `code=` is read as the last one, which would narrow to one concept
        while reporting on several. Asking separately costs requests and
        cannot be wrong about which rows belong to which concept.

        Omitting `concepts` reads every concept for the cohort, which is a
        wider read than a spec needs. Callers that know their concepts should
        pass them.

        `with_clinic` asks for the patient's care unit on every row.
        """
        guids = sorted({g for g in patient_guids if g})
        if not guids:
            return []
        codes: list[str | None] = sorted({c for c in concepts if c}) or [None]

        headers = self._headers(purpose=purpose,
                                research_projects=research_projects)
        work = [(guids[i:i + PATIENTS_PER_REQUEST], code)
                for i in range(0, len(guids), PATIENTS_PER_REQUEST)
                for code in codes]

        def _one(item):
            batch, code = item
            return self._read_batch(batch, code, headers, with_clinic)

        rows: list[dict[str, Any]] = []
        with ThreadPoolExecutor(
                max_workers=min(MAX_CONCURRENCY, len(work))) as pool:
            # `pool.map` re-raises the first exception, which is what should
            # happen: a cohort read that partly failed must not be reported
            # as a complete one.
            for chunk in pool.map(_one, work):
                rows.extend(chunk)
        return rows

    def list_patients(self, *, purpose: str) -> list[str]:
        """Everyone the CDR holds observations for and may show for this
        purpose. Uses the counting mode of its Observation search, so consent
        and audit apply as they do to rows. A CDR that does not know the mode
        answers with a page of rows instead; that is refused, because a page is
        not everyone.
        """
        body = self._get_checked("Observation",
                                 {"_pdhc_counts": "patient,code"},
                                 self._headers(purpose=purpose))
        if body.get("resourceType") != "PdhcCounts":
            raise ReadError("this CDR cannot list its patients")
        return sorted({c["patient"] for c in body.get("counts") or []
                       if c.get("patient")})

    def read_demographics(self, *, purpose: str,
                          patient_guids: Iterable[str],
                          research_projects: Iterable[str] = (),
                          extended: bool = False,
                          ) -> dict[str, dict[str, Any]]:
        """Sex and birth year per patient, from the SAME CDR (2026-11-20).

        `GET /api/v1/fhir/Patient?patient=a,b` — the CDR matches a Patient on
        its own guid. Same headers as the observation read, so the declared
        purpose runs the consent join and an unanswerable ips is a 503 that
        fails closed here too. A patient the CDR withholds is simply absent,
        which the frame reports as missing.

        Only two fields leave this function: `sex` (FHIR gender) and
        `birth_year` (an int). A full birthDate, a name, an identifier — none
        of it is read into the result, whatever the resource holds.

        ``extended=True`` (Phase 3) adds what the Common Pseudonymised CDR
        Format v1.0 carries for local gating, and only when present:
        ``birth_month`` (1-12, never the day), ``consent_flags`` (the compact
        consent block, copied as booleans) and ``federation_token`` (kept on
        the node: it feeds the HyperLogLog sketch and is never projected).
        A key that is absent from the resource is absent here, so "no consent
        block" stays distinguishable from "a consent block saying no".
        """
        guids = sorted({g for g in patient_guids if g})
        out: dict[str, dict[str, Any]] = {}
        if not guids:
            return out
        headers = self._headers(purpose=purpose,
                                research_projects=research_projects)
        for i in range(0, len(guids), PATIENTS_PER_REQUEST):
            batch = guids[i:i + PATIENTS_PER_REQUEST]
            body = self._get_checked(
                "Patient", {"patient": ",".join(batch), "_count": MAX_COUNT},
                headers)
            allowed = set(batch)
            for entry in body.get("entry") or []:
                res = entry.get("resource") or {}
                if res.get("resourceType") != "Patient":
                    continue
                guid = res.get("id")
                if guid not in allowed:
                    raise ReadError(
                        "the CDR returned a Patient that was not asked about "
                        f"({str(guid)[:8]}…) — this read is wider than the "
                        "cohort it was asked for")
                rec = {"sex": _sex_of(res),
                       "birth_year": _birth_year_of(res)}
                if extended:
                    rec.update(_extended_demographics(res))
                out[guid] = rec
        return out

    def _get_checked(self, resource_type: str, params: dict[str, Any],
                     headers: dict[str, str]) -> dict[str, Any]:
        """One FHIR search with the same status handling as the observation
        read: 503 fails closed, 400 is reported, a full page is refused."""
        try:
            r = requests.get(
                f"{self.base_url.rstrip('/')}/api/v1/fhir/{resource_type}",
                params=params, headers=headers, timeout=self.timeout)
        except requests.RequestException as e:
            raise ReadError(f"read failed: {e}") from e
        if r.status_code == 503:
            raise ConsentUnavailable(
                "the consent filter is unavailable — this read fails closed "
                "rather than returning unfiltered data")
        if r.status_code == 400:
            raise ReadError(f"the CDR refused this read: {r.text[:200]}")
        if r.status_code != 200:
            raise ReadError(f"read returned {r.status_code}")
        body = r.json() or {}
        if len(body.get("entry") or []) >= MAX_COUNT:
            raise TruncatedRead(
                f"this read filled cdr's maximum page ({MAX_COUNT} rows)")
        return body

    def _read_batch(self, batch: list[str], code: str | None,
                    headers: dict[str, str],
                    with_clinic: bool = False) -> list[dict[str, Any]]:
        """Read one (patient batch x concept), SPLITTING on truncation.

        cdr has no offset parameter and `Bundle.total` reports the page size,
        so a full page cannot be distinguished from a complete answer and
        must never be reported over. But it is recoverable when more than one
        patient was asked about: half the cohort is half the rows, and the two
        halves together are the same answer.

        Splitting rather than lowering PATIENTS_PER_REQUEST because row
        density is a property of the DATA, not of the client — cdr2 returns
        ~650 rows per patient unfiltered and far fewer with a concept filter,
        so any fixed batch size is either wasteful or occasionally too large.
        This adapts to what the CDR actually returns.

        A single patient that fills the page is NOT recoverable and is raised:
        there is nothing left to subdivide, and a statistic over an unknown
        fraction of one patient's rows reads exactly like a real one.
        """
        try:
            return self._rows(self._search(batch, code, headers, with_clinic),
                              allowed=set(batch))
        except TruncatedRead:
            if len(batch) <= 1:
                raise
            mid = len(batch) // 2
            out: list[dict[str, Any]] = []
            for half in (batch[:mid], batch[mid:]):
                out.extend(self._read_batch(half, code, headers, with_clinic))
            return out

    def _search(self, patient_guids: list[str], code: str | None,
                headers: dict[str, str],
                with_clinic: bool = False) -> dict[str, Any]:
        params: dict[str, Any] = {
            "patient": ",".join(patient_guids),
            "_count": MAX_COUNT,
        }
        if with_clinic:
            params["_pdhc_patient_org"] = "1"
        if code:
            params["code"] = f"{CONCEPT_SYSTEM}|{code}"
        try:
            r = requests.get(
                f"{self.base_url.rstrip('/')}/api/v1/fhir/Observation",
                params=params, headers=headers, timeout=self.timeout)
        except requests.RequestException as e:
            raise ReadError(f"read failed: {e}") from e

        if r.status_code == 503:
            # cdr fails closed when ips cannot answer. So does the node: a
            # missing consent verdict is not a reason to proceed.
            raise ConsentUnavailable(
                "the consent filter is unavailable — this read fails closed "
                "rather than returning unfiltered data")
        if r.status_code == 400:
            # cdr 400s on a malformed search parameter as well as on a refused
            # purpose — a dropped predicate returns more rows than were asked
            # for, so it refuses rather than widening. Both are reportable.
            raise ReadError(f"the CDR refused this read: {r.text[:200]}")
        if r.status_code != 200:
            raise ReadError(f"read returned {r.status_code}")

        body = r.json() or {}
        entries = body.get("entry") or []
        if len(entries) >= MAX_COUNT:
            # cdr offers no offset parameter and `Bundle.total` reports the
            # page size, so a full page is indistinguishable from a complete
            # answer. Refusing is the only honest option: a figure computed
            # over an unknown fraction of a cohort reads as a real figure.
            raise TruncatedRead(
                f"this read filled cdr's maximum page ({MAX_COUNT} rows) and "
                f"the endpoint has no way to fetch the rest — narrow the "
                f"concepts or batch the cohort rather than reporting over a "
                f"truncated read")
        return body

    def _rows(self, bundle: dict[str, Any],
              *, allowed: set[str]) -> list[dict[str, Any]]:
        """FHIR Bundle entries → the flat rows the node projects from.

        The allowlist re-check is the point of this being a method rather than
        a comprehension. cdr ignores an unknown query parameter silently, so
        "the server narrowed by patient" is an assumption until the rows are
        inspected — and if it did not, the node is holding rows for patients
        it excluded, which is the one thing step 3 of the pipeline exists to
        prevent. Raising names the cause; dropping them would leave a node
        that looks correct and reads too widely.
        """
        out: list[dict[str, Any]] = []
        for entry in bundle.get("entry") or []:
            res = entry.get("resource") or {}
            guid = _subject_guid(res)
            if not guid:
                continue
            if guid not in allowed:
                raise ReadError(
                    f"the CDR returned a row for a patient that was not "
                    f"asked about ({guid[:8]}…) — the `patient` filter was "
                    f"not applied, so this read is wider than the cohort it "
                    f"was asked for")
            if may_be_clinical_note(res):
                # T-0022: `_value_of` reads valueString, so a note's text would
                # otherwise become a value. After the allowlist check, so a
                # read that is too wide is still refused.
                continue
            value, unit = _value_of(res)
            row: dict[str, Any] = {
                "patient_guid": guid,
                "concept": _concept_of(res),
                "value": value,
                "unit": unit,
                # Raw calendar time. Coarsened to a day_offset before
                # projection — see app/privacy/coarsen.py (#824). It must not
                # reach an allowlist that was written to keep dates out.
                "effective_at": _effective_at(res),
            }
            clinic = _clinic_of(res)
            if clinic:
                row["clinic"] = clinic
            org = _performer_org(res)
            if org:
                row["meta"] = {"author_org": org}
            out.append(row)
        return out

    def excluded_by_spärr(self, patient_guids, ips_base_url: str, *,
                          source_clinic_id: str | None = None,
                          ips_api_key: str | None = None) -> set[str]:
        """Patients whose data is blocked, excluded ON THE NODE before any
        computation — an aggregate computed over a blocked patient has already
        used their data even if the number is later thrown away.

        Fails CLOSED: any failure to establish a verdict treats every patient
        as blocked rather than none.

        #717. This used to POST to ``/api/v1/blocks/check-bulk``, which has
        never existed — ips has no bulk endpoint at all. Every call 404'd, so
        the gate failed closed on every run and a node could never return a
        single row. The real predicate is per patient and per SOURCE:

            GET /api/v1/patients/<guid>/blocks/check?source_clinic_id=<org>
            Authorization: ApiKey <key>

        Both details matter and both were wrong before: ips's ``require_auth``
        reads ONLY the ``Authorization`` header and silently ignores
        ``X-API-Key``, and spärr is a question about a source, not about a
        patient in isolation. request.pdhc made the identical pair of mistakes
        (see its ips_client docstring) and its filter silently failed OPEN —
        no ServiceRequest was ever hidden. This one failed closed, which is
        the safe direction but equally non-functional.
        """
        guids = sorted({g for g in patient_guids if g})
        if not guids:
            return set()
        if not ips_base_url:
            raise ConsentUnavailable(
                "EPS_BASE_URL (or the deprecated IPS_BASE_URL) is not configured, so spärr cannot be checked "
                "and every patient is treated as blocked")
        if not source_clinic_id:
            raise ConsentUnavailable(
                "this node's policy has no source_clinic_id, so ips cannot be "
                "asked whether this source is blocked. Set it in the node's "
                "policy file; until then every patient is treated as blocked")
        if not ips_api_key:
            raise ConsentUnavailable(
                "EPS_API_KEY (or the deprecated IPS_API_KEY) is not configured, so ips will refuse the spärr "
                "check and every patient is treated as blocked")

        base = ips_base_url.rstrip("/")
        headers = {"Accept": "application/json",
                   "Authorization": f"ApiKey {ips_api_key}"}

        def _one(guid: str) -> tuple[str, bool]:
            resp = requests.get(
                f"{base}/api/v1/patients/{guid}/blocks/check",
                params={"source_clinic_id": source_clinic_id},
                headers=headers, timeout=self.timeout)
            if resp.status_code == 404:
                # Unknown to ips is genuinely "no blocks recorded", not an
                # outage — the same reading request.pdhc takes.
                return guid, False
            if resp.status_code != 200:
                raise ReadError(
                    f"blocks/check for {guid[:8]} returned {resp.status_code}")
            return guid, bool((resp.json() or {}).get("is_blocked"))

        try:
            blocked: set[str] = set()
            # A cohort is many patients and ips answers one at a time, so this
            # is the one place a node fans out. Bounded, because an unbounded
            # pool against a sibling is a denial of service with extra steps.
            with ThreadPoolExecutor(max_workers=min(8, len(guids))) as pool:
                for guid, is_blocked in pool.map(_one, guids):
                    if is_blocked:
                        blocked.add(guid)
            return blocked
        except Exception as e:
            # Deliberately broad. Any failure to establish the verdict must
            # surface as ONE exception type, so a caller handling
            # ConsentUnavailable does not also need a bare except to stay safe.
            raise ConsentUnavailable(
                f"spärr could not be checked ({e}) — every patient is "
                f"treated as blocked rather than none") from e


# ---------------------------------------------------------------------------
# FHIR Observation -> flat row
#
# Deliberately total functions over a Mapping: a missing field is None, never
# an exception. Absence is a fact about the observation (AN-4 reports
# missingness) and a reader that raised on an incomplete resource would make
# one odd row lose a whole cohort's read.
# ---------------------------------------------------------------------------

_GENDERS = frozenset({"male", "female", "other", "unknown"})


def _sex_of(res: dict) -> str | None:
    g = str(res.get("gender") or "").strip().lower()
    return g if g in _GENDERS and g != "unknown" else None


def _birth_year_of(res: dict) -> int | None:
    """FHIR birthDate may be YYYY, YYYY-MM or YYYY-MM-DD; only the year is
    kept. Anything unparseable is missing, not an error."""
    raw = str(res.get("birthDate") or "")
    if len(raw) >= 4 and raw[:4].isdigit():
        return int(raw[:4])
    return None


#: Booleans the consent block may carry (plan §1.3). Anything else in the
#: block is ignored rather than copied: only these gate a read.
CONSENT_FLAG_KEYS = ("quality_followup", "research", "sparr_active",
                     "opt_out_secondary_use")

#: Where a FHIR Patient carries the Common Pseudonymised CDR Format v1.0
#: fields (verified against cdr.pdhc c111a4d `pseudonymised_format.py`):
#:   - `birthDate`: `"YYYY-MM"`
#:   - `urn:pdhc:fhir:extension:federation-token`: `{"url": ..., "valueString": "<hex>"}`
#:   - `urn:pdhc:fhir:extension:consent-flags`: complex extension with nested
#:     `extension: [{"url": "<key>", "valueBoolean"|"valueString": ...}, ...]`.
#: Matched by suffix so legacy/test spellings also work.
_EXT_SUFFIXES = {
    "consent_flags": ("consent_flags", "consent-flags"),
    "federation_token": ("federation_token", "federation-token"),
    "birth_month": ("birth_month", "birth-month"),
}


def _extension(res: dict, field: str) -> Any:
    for ext in res.get("extension") or []:
        if not isinstance(ext, dict):
            continue
        url = str(ext.get("url") or "")
        if url.endswith(_EXT_SUFFIXES[field]):
            for key in ("valueString", "valueInteger", "valueCode"):
                if key in ext:
                    return ext[key]
            if "extension" in ext:
                subs = ext.get("extension")
                if not isinstance(subs, list) or not subs:
                    return subs  # fail-closed: present but malformed/empty
                parsed: dict[str, Any] = {}
                for sub in subs:
                    if not isinstance(sub, dict) or not sub.get("url"):
                        return []  # fail-closed: present but malformed sub-extension
                    if "valueBoolean" in sub:
                        parsed[sub["url"]] = sub["valueBoolean"]
                    elif "valueString" in sub:
                        parsed[sub["url"]] = sub["valueString"]
                return parsed
    return None


def _birth_month_of(res: dict) -> int | None:
    raw = res.get("birth_month")
    if raw is None:
        raw = _extension(res, "birth_month")
    if raw is None:
        text = str(res.get("birthDate") or "")
        raw = text[5:7] if len(text) >= 7 and text[4] == "-" else None
    try:
        month = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None
    return month if month is not None and 1 <= month <= 12 else None


def _consent_flags_of(res: dict) -> tuple[bool, Any]:
    """(present, flags). ``flags`` is a dict of booleans, or None when the
    block is present but unreadable — which gates as a refusal."""
    if "consent_flags" in res:
        raw = res.get("consent_flags")
    else:
        raw = _extension(res, "consent_flags")
        if raw is None:
            return False, None
    if isinstance(raw, str):
        import json
        try:
            raw = json.loads(raw)
        except ValueError:
            return True, None
    if not isinstance(raw, dict):
        return True, None
    return True, {k: raw[k] for k in CONSENT_FLAG_KEYS
                  if isinstance(raw.get(k), bool)}


def _federation_token_of(res: dict) -> str | None:
    tok = res.get("federation_token") or _extension(res, "federation_token")
    if not tok:
        for ident in res.get("identifier") or []:
            if "federation" in str((ident or {}).get("system") or ""):
                tok = ident.get("value")
                break
    return str(tok) if tok else None


def _extended_demographics(res: dict) -> dict[str, Any]:
    out: dict[str, Any] = {"birth_month": _birth_month_of(res)}
    present, flags = _consent_flags_of(res)
    if present:
        out["consent_flags"] = flags
    tok = _federation_token_of(res)
    if tok:
        out["federation_token"] = tok
    return out


def _subject_guid(res: dict) -> str | None:
    """`subject.reference` is "Patient/<guid>"; the identifier form is the
    fallback for a producer that sent one instead."""
    subject = res.get("subject") or {}
    ref = subject.get("reference") or ""
    if ref:
        return ref.rsplit("/", 1)[-1] or None
    return (subject.get("identifier") or {}).get("value") or None


def _concept_of(res: dict) -> str | None:
    """The BARE concept guid, which is what the spec's `from` names and what
    `node/frame.py` matches on — not the canonical URI it is stored under.

    A PDHC coding is preferred over any other; LOINC and friends are real
    external code systems, and picking whichever the producer listed first
    would make the concept a row's `concept` depend on array order.
    """
    codings = (res.get("code") or {}).get("coding") or []
    for coding in codings:
        system = (coding.get("system") or "").rstrip("/")
        if system in _CONCEPT_SYSTEMS and coding.get("code"):
            return coding["code"]
    for coding in codings:
        if coding.get("code"):
            return coding["code"]
    return None


def _value_of(res: dict) -> tuple[Any, Any]:
    """(value, unit). `valueQuantity` carries both; the other value[x] forms
    carry no unit, and `frame._numeric` coerces a numeric string."""
    vq = res.get("valueQuantity")
    if isinstance(vq, dict):
        return vq.get("value"), vq.get("unit") or vq.get("code")
    for key in ("valueInteger", "valueString", "valueBoolean"):
        if key in res:
            return res[key], None
    cc = res.get("valueCodeableConcept")
    if isinstance(cc, dict):
        coding = (cc.get("coding") or [{}])[0]
        return coding.get("code") or cc.get("text"), None
    return None, None


def _effective_at(res: dict) -> str | None:
    """A period's START, not its end: an observation is placed at the moment
    it began, and `day_offset` is measured from an index event that is itself
    a start."""
    when = res.get("effectiveDateTime")
    if when:
        return when
    period = res.get("effectivePeriod") or {}
    if period.get("start"):
        return period["start"]
    # `issued` is when the CDR received it, not when it happened. Used only as
    # a last resort and worth knowing when a day_offset looks shifted.
    return res.get("issued") or None


def _clinic_of(res: dict) -> str | None:
    """The patient's care unit, as the CDR states it when asked."""
    for tag in (res.get("meta") or {}).get("tag") or []:
        if isinstance(tag, dict) and tag.get("system") == PATIENT_ORG_TAG:
            return tag.get("code") or None
    return None


def _performer_org(res: dict) -> str | None:
    """The DECLARED performer org. See the module docstring: cdr's attested
    `author_org_guid` lives on clinical_context and is not in this resource,
    so this is the submitter's claim and nothing stronger."""
    for performer in res.get("performer") or []:
        if not isinstance(performer, dict):
            continue
        ident = (performer.get("identifier") or {}).get("value")
        if ident:
            return ident
        ref = performer.get("reference") or ""
        if ref:
            return ref.rsplit("/", 1)[-1] or None
    return None
