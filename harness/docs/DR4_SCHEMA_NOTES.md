# DR4 control ingestion, 2 December 2026

This is a **separate, maintainer-only probe** of a published control. It does
not switch the harness to DR4, rescore held candidates, or alter any sealed
code, DR3 datasets, or control split.

```sh
cd harness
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
  Only bounded, source-verified VOTable TABLEDATA is counted; other
  serializations fail closed pending a verified parser. The transport check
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
