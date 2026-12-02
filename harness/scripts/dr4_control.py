"""Bounded Gaia DR4 control probe. Does not enable DR4 for science runs."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import re
import sys
from urllib.parse import urlencode
from urllib.request import Request
import zipfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness2.universe.connectors.public_archives import (  # noqa: E402
    ArchiveError, GAIA_TAP, PublicSkyConnector, atomic_json, parse_votable,
)

CONTROLS = {"BH1": "4373465352415301632", "BH2": "5870569352746779008"}
MATCH_FIELDS = ("source_id", "dr3_source_id", "probable_match",
                "angular_distance", "magnitude_difference")
BH_FIELDS = ("source_id", "gaia_black_hole_name", "special_solution_flag", "solution_type", "subtype")
TERMS = ("a_thiele_innes", "b_thiele_innes", "f_thiele_innes", "g_thiele_innes")
MEASUREMENTS = ("parallax", "period", *TERMS)
ORBIT_FIELDS = ("source_id", "solution_type", "subtype", *MEASUREMENTS,
                *(f"{x}_error" for x in MEASUREMENTS), "bit_index", "correlations", "gof")
ENDPOINT = "https://gea.esac.esa.int/data-server/data"
CAP = 8 * 1024 * 1024
LIMIT = 16


def source_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) >= 2**63:
        raise ValueError("expected a lossless Gaia source ID")
    return value


def mapped_id(rows, dr3_id):
    if len(rows) >= LIMIT:
        raise ValueError("crossmatch may be truncated; no unique mapping established")
    matches = []
    for row in rows:
        if source_id(row.get("dr3_source_id")) != dr3_id:
            raise ValueError("unexpected DR3 ID in crossmatch")
        target = source_id(row.get("source_id"))
        if row.get("probable_match") is True:
            matches.append(target)
    if len(matches) != 1:
        raise ValueError(f"expected one probable DR4 counterpart, got {len(matches)}")
    return matches[0]


def confirm_control(rows, dr4_id, control):
    if not rows or len(rows) >= LIMIT:
        raise ValueError("curated control result empty or possibly truncated")
    expected = f"Gaia {control}".casefold()
    for row in rows:
        if source_id(row.get("source_id")) != dr4_id:
            raise ValueError("unexpected source ID in curated result")
    named = [row for row in rows if " ".join(str(row.get("gaia_black_hole_name", "")).split()).casefold()
             == expected]
    if not named:
        raise ValueError(f"the mapped source is not named Gaia {control} in the curated table")
    return named


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def orbit_preview(rows, dr4_id):
    if len(rows) >= LIMIT:
        raise ValueError("orbit result may be truncated")
    if not rows:
        raise ValueError("no NSS two-body solution returned")
    previews = []
    for row in rows:
        if source_id(row.get("source_id")) != dr4_id:
            raise ValueError("unexpected source ID in NSS result")
        if not isinstance(row.get("solution_type"), str) or not row["solution_type"].strip():
            raise ValueError("missing DR4 solution_type")
        c = row.get("correlations")
        if isinstance(c, list):
            n = (1 + math.isqrt(1 + 8 * len(c))) // 2
            is_triangle = bool(c) and n * (n - 1) // 2 == len(c)
            good = all(finite(x) and abs(x) <= 1 for x in c)
        else:
            is_triangle = good = False
        previews.append({
            "solution_type": row["solution_type"], "subtype": row.get("subtype"),
            "goodness_of_fit": row.get("gof"),
            "measurements": {x: row.get(x) for x in MEASUREMENTS},
            "standard_errors": {x: row.get(f"{x}_error") for x in MEASUREMENTS},
            "has_photocentre_inputs": all(finite(row.get(x)) for x in MEASUREMENTS)
            and row["parallax"] > 0 and row["period"] > 0,
            "covariance": {"bit_index": row.get("bit_index"),
                           "vector_length": len(c) if isinstance(c, list) else None,
                           "finite_triangle": is_triangle and good,
                           "status": "PARAMETER_ORDER_UNVERIFIED"},
        })
    return previews


def epoch_rows(raw, expected):
    """Accept bounded TABLEDATA only; an HTML/empty/unknown response is not a pass."""
    if zipfile.is_zipfile(io.BytesIO(raw)):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = [m for m in archive.infolist() if not m.is_dir()]
            if len(members) != 1 or members[0].file_size > CAP:
                raise ValueError("unexpected DataLink ZIP members or expansion size")
            with archive.open(members[0]) as member:
                raw = member.read(CAP + 1)
    if len(raw) > CAP:
        raise ValueError("epoch payload exceeds cap")
    # DataLink VOTables need not contain TAP QUERY_STATUS. Require a real
    # TABLEDATA result and reject explicit service errors before using it.
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)", raw, re.I):
        raise ValueError("unsupported XML declarations")
    root = ET.fromstring(raw)
    local = lambda e: e.tag.rsplit("}", 1)[-1]
    if local(root) != "VOTABLE":
        raise ValueError("DataLink did not return a VOTable")
    if not any(local(e) == "INFO" and e.get("name", "").upper() == "QUERY_STATUS" for e in root.iter()):
        root.insert(0, ET.Element("INFO", {"name": "QUERY_STATUS", "value": "OK"}))
    rows = parse_votable(ET.tostring(root), required=("source_id",))
    if not rows or any(source_id(row.get("source_id")) != expected for row in rows):
        raise ValueError("epoch result is empty or contains a different source")
    return {"row_count": len(rows), "columns": sorted(rows[0])}


def fetch_epoch(connector, dr4_id, evidence):
    url = ENDPOINT + "?" + urlencode({
        "ID": source_id(dr4_id), "RELEASE": "Gaia DR4", "RETRIEVAL_TYPE": "EPOCH_ASTROMETRY",
        "DATA_STRUCTURE": "DATAMODEL_STANDARD", "FORMAT": "votable",
        "VALID_DATA": "false", "USE_ZIP_ALWAYS": "true",
    })
    with connector.opener.open(Request(url), timeout=connector.timeout) as response:
        raw = response.read(CAP + 1)
    if not raw or len(raw) > CAP:
        raise ValueError("empty or over-limit DataLink response")
    digest = hashlib.sha256(raw).hexdigest()
    evidence.mkdir(parents=True, exist_ok=True)
    path = evidence / f"epoch-{dr4_id}-{digest}.payload"
    if not path.exists():
        with path.open("xb") as handle:
            handle.write(raw)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("stored epoch evidence does not match the payload")
    return {"endpoint": ENDPOINT, "bytes": len(raw), "sha256": digest,
            "raw_file": path.name, **epoch_rows(raw, dr4_id)}


def probe(control, connector, fetch_epochs):
    dr3_id = CONTROLS[control]
    report = {"control": control, "dr3_source_id": dr3_id, "release": "gaiadr4",
              "mode": "live", "checked_utc": datetime.now(timezone.utc).isoformat(),
              "stages": {}, "science_ready": False}
    stage = "map"
    try:
        mapping = connector.tap(
            GAIA_TAP, f"SELECT TOP {LIMIT} {','.join(MATCH_FIELDS)} FROM gaiadr4.dr3_neighbourhood "
            f"WHERE dr3_source_id = {dr3_id}", LIMIT, required=MATCH_FIELDS,
        )
        report["stages"][stage] = {"provenance": mapping.provenance, "rows": mapping.rows}
        dr4_id = mapped_id(mapping.rows, dr3_id)
        report["dr4_source_id"] = dr4_id
        report["stages"][stage]["status"] = "OK"
        stage = "identity"
        curated = connector.tap(
            GAIA_TAP, f"SELECT TOP {LIMIT} {','.join(BH_FIELDS)} FROM gaiadr4.bh_two_body_orbit "
            f"WHERE source_id = {dr4_id}", LIMIT, required=BH_FIELDS,
        )
        report["stages"][stage] = {"provenance": curated.provenance}
        report["stages"][stage]["named_solutions"] = confirm_control(curated.rows, dr4_id, control)
        report["stages"][stage]["status"] = "OK"
        stage = "orbit"
        orbit = connector.tap(
            GAIA_TAP, f"SELECT TOP {LIMIT} {','.join(ORBIT_FIELDS)} FROM gaiadr4.nss_two_body_orbit "
            f"WHERE source_id = {dr4_id}", LIMIT, required=ORBIT_FIELDS,
        )
        report["stages"][stage] = {"provenance": orbit.provenance}
        report["stages"][stage]["solutions"] = orbit_preview(orbit.rows, dr4_id)
        report["stages"][stage]["status"] = "OK"
        stage = "epoch"
        report["stages"][stage] = {"status": "OK", **fetch_epochs(connector, dr4_id)}
    except (ArchiveError, ValueError, OSError, zipfile.BadZipFile, ET.ParseError) as exc:
        report["stages"].setdefault(stage, {}).update(status="BLOCKED", error=str(exc))
        report["status"] = "BLOCKED"
        return report
    report["status"] = "ACQUIRED_NEEDS_SCIENCE_REVIEW"
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", choices=CONTROLS, default="BH1")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    evidence = args.out.with_suffix(".evidence")
    conn = PublicSkyConnector(cache_dir=evidence, timeout=25, retries=0, max_bytes=CAP)
    report = probe(args.control, conn, lambda c, sid: fetch_epoch(c, sid, evidence))
    atomic_json(args.out, report)
    print(json.dumps({k: report[k] for k in ("status", "control", "science_ready")}))
    return 2 if report["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    sys.exit(main())
