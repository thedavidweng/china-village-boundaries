# Cleanup lessons

## 2026-12-06

- Duplicate-column suffixes can collide with source names. For example,
  `name, name, name_2` previously produced two `name_2` labels, which Parquet
  rejects. Reserve all source names and every generated name before choosing
  the next suffix. Preserve original names, column order, and values.
- Regression checks: `python3 -B -m unittest discover -s tools -v`.
  The helper imports without GIS dependencies. Full dataset export requires
  the source archives and the GIS dependencies documented in `GEOPARQUET.md`.
