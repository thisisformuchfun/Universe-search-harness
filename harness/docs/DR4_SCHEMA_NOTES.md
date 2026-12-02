# DR4 control ingestion, 2 December 2026

This is a **separate, maintainer-only probe** of a published control. It does
not switch the harness to DR4, rescore held candidates, or alter any sealed
code, DR3 datasets, or control split.

```sh
cd harness
python -m pip install -r requirements-dr4-control.txt  # optional for BINARY2
python scripts/dr4_control.py --control BH1 --out runs/dr4-control/BH1.json
```

- Map the exact DR3 ID through the official
  [DR3 neighbourhood](https://gaia.aip.de/metadata/gaiadr4/dr3_neighbourhood/).
  Proceed only with one archive-flagged probable match and a non-truncated
  result. Before retrieving its general NSS orbit, cross-check the exact
  mapped ID against Gaia BH1 or BH2 by name in the curated
  [black-hole table](https://gaia.aip.de/metadata/gaiadr4/bh_two_body_orbit/).
  Retain the special-solution flag, and do not conflate a curated fit with
  the general NSS fit.
- Query the matched ID in the DR4
  [NSS two-body table](https://gaia.aip.de/metadata/gaiadr4/nss_two_body_orbit/).
  The preview maps DR4 `gof` to a readable name and keeps native solution
  type, subtype, angular Thiele-Innes A/B/F/G (mas), parallax (mas), period
  (days), and formal errors. DR3's `nss_solution_type`, C/H fields and
  `corr_vec` must not be required by this query. This does not validate
  the science equivalence of a DR3 and DR4 solution.
- DR4 publishes `correlations` as a column-major upper triangle plus
  `bit_index`. The probe reports shape and finite values only. A match to
  a DR3 vector length or bit-mask value does not establish DR4 parameter
  ordering. Do not compute a derived covariance or substitute independent
  errors until that ordering is verified for the served DR4 solution.
- Fetch [epoch astrometry](https://gaia.aip.de/metadata/gaiadr4/epoch_astrometry/)
  by mapped source ID using ESA DataLink's
  [published retrieval options](https://docs.astropy.org/projects/astroquery/en/latest/api/astroquery.gaia.GaiaClass.html).
  Bounded, source-verified VOTable TABLEDATA or BINARY2 is accepted. BINARY2
  requires the optional pinned Astropy dependency. External streams, mixed
  source responses and unsupported serializations fail closed. The transport check
  is not an epoch refit. Keep raw response evidence alongside the report.
  A refit comparison also needs [NSS epoch flags](https://gaia.aip.de/metadata/gaiadr4/nss_epoch_flags/)
  matched to the source, solution and transit; epoch availability alone is
  not an indication that every observation went into the reported fit.
- `BLOCKED` (exit 2) means a stage did not complete. Never substitute a
  fixture or cached row. `ACQUIRED_NEEDS_SCIENCE_REVIEW` means retrieval
  completed, not that DR4 is ready. Inspect the retained metadata, units and
  covariance before use.

Next gate: verify a live mapped control, establish the DR4 covariance parameter
order and units from the release data model, and validate epoch fields with a
control refit. Only then extend guarded science code in a reviewed change.

### BINARY2 offline check

The [Orbitize mirror of ESA's June prerelease RAW epoch fixture](https://github.com/sblunt/orbitize/blob/main/orbitize/example_data/GAIA_DR4_PRERELEASE_EPOCH_ASTROMETRY_RAW.xml)
(SHA-256 `f81f4dc11064b72d99f536e3d34365694b839629b424d8247a4b5501016f3ce3`)
reports `Gaia DR4_RC3` and uses BINARY2. Astropy read 1,008 rows across 12
sources with signed 64-bit source and transit IDs. A four-column subset of
source `1457486023639239296` was serialized back to BINARY2 and accepted
by this probe (115 rows), and the unfiltered file was correctly rejected
as mixed-source. This is a prerelease serialization check, not a validation
of the live final-release STANDARD response or the orbit.
