#!/usr/bin/env python3
"""Export the village-boundary Shapefile release assets to GeoParquet (ZSTD).

Reproducible export for
https://github.com/thedavidweng/china-village-boundaries/issues/10

Usage:
    pip install "geopandas==1.2.1" "pyarrow==26.0.1" "pyogrio==0.11.1" pypinyin
    # download the release's village-boundaries-*.zip into ./src, then:
    python3 tools/export_geoparquet.py --src src --out out --manifest manifest.json

Output:
  - one GeoParquet file per source Shapefile: <province>__<pinyin-name>.parquet
    (ASCII names, because GitHub release asset names strip non-ASCII characters;
    the original Chinese stem is recorded in the manifest)
  - a machine-readable manifest.json with sha256, byte counts, feature counts,
    CRS, geometry types, columns and generator versions.

Properties of the output:
  - GeoParquet spec 1.1.0 metadata plus covering bbox (row-group bounding boxes)
  - ZSTD compression, level 15
  - up to 100,000 features per row group
  - rows spatially sorted by Hilbert curve distance where computable
  - CRS, attributes, NULLs and geometry types preserved as-read by GDAL;
    no reprojection or schema harmonization is applied

Serialization tolerances (see GEOPARQUET.md for details):
  - duplicate DBF field names (an artifact of the 11-byte truncation limit in
    some sources) are suffixed _2, _3 because Parquet requires unique columns
  - truncated multi-byte UTF-8 field names have incomplete trailing bytes
    replaced with '_' so strict readers can decode them
  - mixed-encoding datasets (GBK attribute values) are read with encoding=GBK
    as a fallback, and double-decoded non-ASCII column names are reversed where
    possible
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from multiprocessing import Pool
from pathlib import Path

ROW_GROUP_SIZE = 100_000
ZSTD_LEVEL = 15
WORKERS = 6
_NON_ALNUM_RE = re.compile(r"[^a-zA-Z0-9]+")


def fixname(name: str) -> str:
    """Zip entries written without the UTF-8 flag hold UTF-8 (sometimes GBK)
    bytes mis-decoded as CP437 by zipfile. Transcode them back."""
    for enc in ("utf-8", "gbk"):
        try:
            return name.encode("cp437").decode(enc)
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return name


def ascii_name(stem: str) -> str:
    """ASCII (pinyin) slug for a unicode shapefile stem."""
    from pypinyin import lazy_pinyin

    py = "".join(lazy_pinyin(stem))
    return _NON_ALNUM_RE.sub("-", py).strip("-").lower()


def repair_dbf(dbf_path: Path):
    """Repair DBF field-name bytes that are not valid UTF-8 (a multi-byte
    character truncated at the 11-byte limit). Replaces trailing incomplete
    bytes with '_' in the extracted copy. Returns list of (hex, fixed) pairs."""
    changed = []
    patches = []
    with open(dbf_path, "rb") as f:
        prefix = f.read(32)
        header_len = int.from_bytes(prefix[8:10], "little")
        descriptors = bytearray(f.read(max(header_len - 32, 0)))
    pos = 0
    while pos < len(descriptors) and descriptors[pos] != 0x0D:
        name_raw = bytes(descriptors[pos : pos + 11])
        nul = name_raw.find(b"\x00")
        nb = name_raw[:nul] if nul >= 0 else name_raw
        try:
            nb.decode("utf-8")
        except UnicodeDecodeError as e:
            fixed = nb[: e.start] + b"_" * (len(nb) - e.start)
            patches.append((pos, fixed))
            changed.append((nb.hex(), fixed.decode("utf-8")))
        pos += 32
    if patches:
        with open(dbf_path, "r+b") as f:
            for pos, fixed in patches:
                f.seek(32 + pos)
                f.write(fixed)
    return changed


def safe_target(root: Path, name: str, resolved_root: Path | None = None) -> Path:
    """Resolve an archive member path inside root, rejecting traversal."""
    base = resolved_root if resolved_root is not None else root.resolve()
    target = (base / name).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise ValueError(f"unsafe path in archive: {name!r}")
    return target


def extract_zip(zpath: Path, ext_root: Path):
    prov = zpath.stem.replace("village-boundaries-", "")
    dest = ext_root / prov
    if dest.exists():
        return prov, sorted(dest.rglob("*.shp"))
    # extract into a temp dir renamed into place only on success, so an
    # interrupted extraction is never mistaken for a complete one
    tmp = ext_root / (prov + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    resolved_tmp = tmp.resolve()
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            fn = info.filename if (info.flag_bits & 0x800) else fixname(info.filename)
            target = safe_target(tmp, fn, resolved_tmp)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as f, open(target, "wb") as o:
                    shutil.copyfileobj(f, o, length=1 << 20)
    tmp.rename(dest)
    return prov, sorted(dest.rglob("*.shp"))


def extract_zips(zpaths, ext_root: Path, workers: int):
    """Extract province archives concurrently while keeping input ordering."""
    zpaths = list(zpaths)
    if not zpaths:
        return []
    max_workers = max(1, min(workers, len(zpaths)))
    extract = partial(extract_zip, ext_root=ext_root)
    if max_workers == 1:
        return [extract(zpath) for zpath in zpaths]
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        return list(executor.map(extract, zpaths))


def sha256sum(p: Path, chunk=1 << 26) -> str:
    """Return the hex SHA256 of p. chunk is kept for backwards compatibility."""
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def dedupe_columns(cols):
    """Parquet requires unique column names; suffix repeats with _2, _3."""
    counts = {}
    used = set(cols)
    out = []
    for c in cols:
        if c not in counts:
            counts[c] = 1
            out.append(c)
        else:
            counts[c] += 1
            name = f"{c}_{counts[c]}"
            while name in used:
                counts[c] += 1
                name = f"{c}_{counts[c]}"
            used.add(name)
            out.append(name)
    return out


def duplicate_stems(shps):
    counts = Counter(Path(s).stem for s in shps)
    return frozenset(stem for stem, count in counts.items() if count > 1)


def resolve_output_name(prov: str, shp, duplicate_stems) -> str:
    shp = Path(shp)
    stem = shp.stem
    if stem in duplicate_stems:
        return f"{prov}__{ascii_name(stem)}-{ascii_name(shp.parent.name)}.parquet"
    return f"{prov}__{ascii_name(stem)}.parquet"


def recover_gbk_columns(columns, geom_col):
    """Reverse double-decoded (GBK-as-UTF8) column names where possible."""
    newcols = {}
    for c in columns:
        if c == geom_col:
            continue
        try:
            newcols[c] = c.encode("gbk").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            try:
                newcols[c] = c.encode("gbk").decode("utf-8", "replace")
            except UnicodeEncodeError:
                pass
    return newcols


def convert_one(args):
    prov, shp, zipname, out_dir, ext_root, *duplicate_flag = args
    import pyogrio

    shp = Path(shp)
    stem = shp.stem  # extraction already fixed filename encodings
    if duplicate_flag:
        duplicate = bool(duplicate_flag[0])
    else:
        # Backwards-compatible direct calls use the legacy 5-tuple and scan here.
        duplicate = stem in duplicate_stems(Path(ext_root, prov).rglob("*.shp"))
    outname = resolve_output_name(prov, shp, frozenset((stem,)) if duplicate else frozenset())
    outpath = Path(out_dir) / outname
    if outpath.exists():
        # reuse the previous conversion: record it in the manifest all the same,
        # so re-runs don't silently drop artifacts from the checksum list
        try:
            import pyarrow.parquet as _pq
            meta = _pq.read_metadata(outpath)
            return {
                "file": outname,
                "province": prov,
                "source_shapefile_stem": stem,
                "source_zip": zipname,
                "bytes": outpath.stat().st_size,
                "sha256": sha256sum(outpath),
                "feature_count": meta.num_rows,
                "reused_existing": True,
            }, None
        except Exception:
            pass  # corrupt partial output: fall through and reconvert

    dbf = shp.with_suffix(".dbf")
    if dbf.exists():
        repair_dbf(dbf)

    t0 = time.time()
    enc_used = "utf-8"
    try:
        gdf = pyogrio.read_dataframe(shp)
    except Exception:
        try:
            gdf = pyogrio.read_dataframe(shp, encoding="GBK")
            enc_used = "gbk"
        except Exception as e2:
            return None, f"{prov}/{stem}: {type(e2).__name__}: {e2}"

    if enc_used == "gbk":
        gdf = gdf.rename(columns=recover_gbk_columns(gdf.columns, gdf.geometry.name))

    gdf.columns = dedupe_columns(list(gdf.columns))
    n = len(gdf)
    crs = gdf.crs
    spatial_sorted = False
    try:
        import numpy as np

        # quicksort matches the DataFrame.sort_values default ordering, including ties.
        order = np.argsort(gdf.geometry.hilbert_distance().to_numpy(), kind="quicksort")
        gdf = gdf.iloc[order].reset_index(drop=True)
        spatial_sorted = True
    except Exception:
        pass

    tmp_outpath = Path(str(outpath) + ".tmp")
    try:
        gdf.to_parquet(
            tmp_outpath,
            compression="zstd",
            compression_level=ZSTD_LEVEL,
            row_group_size=min(max(n, 1), ROW_GROUP_SIZE),
            index=False,
            write_covering_bbox=True,
        )
        os.replace(tmp_outpath, outpath)
    except Exception as e:
        tmp_outpath.unlink(missing_ok=True)
        return None, f"{prov}/{stem}: write failed: {type(e).__name__}: {e}"

    dur = time.time() - t0
    rec = {
        "file": outname,
        "province": prov,
        "source_shapefile_stem": stem,
        "source_zip": zipname,
        "bytes": outpath.stat().st_size,
        "sha256": sha256sum(outpath),
        "feature_count": int(n),
        "geometry_types": sorted({str(t) for t in gdf.geometry.geom_type.unique()}),
        "crs": crs.to_string() if crs else None,
        "encoding_used": enc_used,
        "spatial_sorted_hilbert": spatial_sorted,
        "conversion_seconds": round(dur, 2),
        "columns": [str(c) for c in gdf.columns if c != gdf.geometry.name],
    }
    return rec, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="src", help="directory with village-boundaries-*.zip release assets")
    ap.add_argument("--out", default="out", help="output directory for .parquet files")
    ap.add_argument("--extract", default="extract", help="scratch directory for unzipped shapefiles")
    ap.add_argument("--manifest", default="manifest.json")
    ap.add_argument("--workers", type=int, default=WORKERS)
    args = ap.parse_args()

    src, out, ext = Path(args.src), Path(args.out), Path(args.extract)
    out.mkdir(parents=True, exist_ok=True)
    ext.mkdir(parents=True, exist_ok=True)
    workers = max(1, args.workers)

    jobs = []
    zpaths = sorted(src.glob("village-boundaries-*.zip"))
    for zpath, (prov, shps) in zip(zpaths, extract_zips(zpaths, ext, workers)):
        if not shps:
            print(f"WARNING: no shapefiles in {zpath.name}", file=sys.stderr)
        dupes = duplicate_stems(shps)
        for shp in shps:
            jobs.append((prov, str(shp), zpath.name, str(out), str(ext), shp.stem in dupes))
    print(f"{len(jobs)} shapefiles found", flush=True)

    results, errors = [], []
    with Pool(workers) as pool:
        for rec, err in pool.imap_unordered(convert_one, jobs):
            if rec:
                results.append(rec)
                if rec.get("reused_existing"):
                    print(f"REUSED {rec['file']}", flush=True)
                else:
                    print(f"OK {rec['file']}: {rec['feature_count']} features, "
                          f"{rec['bytes']/1e6:.1f} MB, {rec['conversion_seconds']}s, enc={rec['encoding_used']}", flush=True)
            if err:
                errors.append(err)
                print(f"ERROR {err}", file=sys.stderr, flush=True)

    import geopandas
    import pyarrow
    import pyogrio

    meta = {
        "generator": "tools/export_geoparquet.py (geopandas/pyarrow)",
        "versions": {
            "geopandas": geopandas.__version__,
            "pyarrow": pyarrow.__version__,
            "pyogrio": pyogrio.__version__,
            "python": sys.version.split()[0],
        },
        "geoparquet_spec": "1.1.0 (with covering bbox metadata)",
        "compression": f"zstd level {ZSTD_LEVEL}",
        "row_group_size": f"up to {ROW_GROUP_SIZE} features per row group",
        "spatial_ordering": "hilbert curve",
        "artifacts": sorted(results, key=lambda r: r["file"]),
        "errors": errors,
    }
    Path(args.manifest).write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    print(f"DONE: {len(results)} artifacts, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
