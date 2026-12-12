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
    # ESA documents the curated designation as Gaia-BHnn.
    expected = {f"Gaia-{control}".casefold(), f"Gaia {control}".casefold()}
    for row in rows:
        if source_id(row.get("source_id")) != dr4_id:
            raise ValueError("unexpected source ID in curated result")
    named = [row for row in rows if " ".join(str(row.get("gaia_black_hole_name", "")).split()).casefold()
             in expected]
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


def binary_epoch_table(raw):
    """Parse inlined BINARY2 with Astropy; never reinterpret IDs as floats."""
    try:
        from astropy.io.votable import parse_single_table
    except ImportError as exc:
        raise ValueError("BINARY2 support needs requirements-dr4-control.txt") from exc
    try:
        return parse_single_table(io.BytesIO(raw), verify="warn").to_table(use_names_over_ids=True)
    except (ValueError, TypeError, OSError, OverflowError, EOFError) as exc:
        raise ValueError(f"invalid BINARY2 epoch table: {exc}") from exc


def epoch_rows(raw, expected, *, required_release=None):
    """Summarize a bounded single-source VOTable; refuse external stream URLs."""
    source_id(expected)
    if len(raw) > CAP:
        raise ValueError("epoch payload exceeds cap")
    if zipfile.is_zipfile(io.BytesIO(raw)):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = [m for m in archive.infolist() if not m.is_dir()]
            if len(members) != 1 or members[0].file_size > CAP:
                raise ValueError("unexpected DataLink ZIP members or expansion size")
            with archive.open(members[0]) as member:
                raw = member.read(CAP + 1)
    if len(raw) > CAP:
        raise ValueError("epoch payload exceeds cap")
    # Force UTF-8 before XML parsing so declarations cannot sneak past checks
    # by being encoded as UTF-16 or UTF-32.
    decoded = raw.decode("utf-8-sig")
    if "\x00" in decoded or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", decoded, re.I):
        raise ValueError("unsupported XML declarations")
    root = ET.fromstring(decoded)
    local = lambda e: e.tag.rsplit("}", 1)[-1]
    if local(root) != "VOTABLE":
        raise ValueError("DataLink did not return a VOTable")
    statuses = [e for e in root.iter() if local(e) == "INFO" and e.get("name", "").upper() == "QUERY_STATUS"]
    if any(e.get("value", "").upper() != "OK" for e in statuses):
        raise ValueError("DataLink reported an error or overflow")
    tables = [e for e in root.iter() if local(e) == "TABLE"]
    if len(tables) != 1:
        raise ValueError("expected exactly one epoch table")
    fields = [e.get("name") or e.get("ID") for e in tables[0] if local(e) == "FIELD"]
    if None in fields or len(set(fields)) != len(fields) or "source_id" not in fields:
        raise ValueError("missing or ambiguous epoch fields")
    releases = {e.get("value") for e in root.iter()
                if local(e) == "PARAM" and e.get("name", "").casefold() == "release"}
    if len(releases) > 1 or (required_release is not None and releases and releases != {required_release}):
        raise ValueError(f"unexpected epoch release: {sorted(str(v) for v in releases)}")
    formats = [local(e) for e in tables[0].iter() if local(e) in {"TABLEDATA", "BINARY2", "BINARY", "FITS"}]
    if formats == ["TABLEDATA"]:
        if not statuses:
            root.insert(0, ET.Element("INFO", {"name": "QUERY_STATUS", "value": "OK"}))
        rows = parse_votable(ET.tostring(root), required=("source_id",))
        sources = [row.get("source_id") for row in rows]
    elif formats == ["BINARY2"]:
        streams = [e for e in root.iter() if local(e) == "STREAM"]
        if len(streams) != 1 or streams[0].attrib != {"encoding": "base64"} or not streams[0].text:
            raise ValueError("only inlined base64 BINARY2 streams are supported")
        # Re-serialize the checked tree instead of handing the raw XML to a
        # second parser with potentially different encoding rules.
        table = binary_epoch_table(ET.tostring(root))
        if "source_id" not in table.colnames:
            raise ValueError("BINARY2 epoch source_id missing")
        ids = table["source_id"]
        if ids.ndim != 1 or ids.dtype.kind != "i" or ids.dtype.itemsize != 8:
            raise ValueError("BINARY2 source IDs must be signed 64-bit integers")
        if getattr(ids, "mask", None) is not None and ids.mask.any():
            raise ValueError("BINARY2 source IDs include nulls")
        sources = [str(int(v)) for v in ids]
    else:
        raise ValueError("unsupported epoch table serialization")
    if not sources or any(source_id(value) != expected for value in sources):
        raise ValueError("epoch result is empty or contains a different source")
    return {"row_count": len(sources), "columns": sorted(fields), "serialization": formats[0],
            "reported_release": next(iter(releases), None)}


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
            "raw_file": path.name, **epoch_rows(raw, dr4_id, required_release="Gaia DR4")}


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
