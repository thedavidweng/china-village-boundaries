import hashlib
import subprocess
import sys
import tempfile
import tracemalloc
import types
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path

from export_geoparquet import (
    ascii_name,
    dedupe_columns,
    duplicate_stems,
    extract_zip,
    extract_zips,
    fixname,
    recover_gbk_columns,
    repair_dbf,
    resolve_output_name,
    safe_target,
    sha256sum,
)

TOOLS_DIR = Path(__file__).resolve().parent


def make_dbf(field_names, payload=b"record payload\x00\xff", ldid=0xF0):
    header_len = 32 + 32 * len(field_names) + 1
    header = bytearray(32)
    header[0] = 0x03
    header[1:4] = bytes((126, 12, 25))
    header[4:8] = (1).to_bytes(4, "little")
    header[8:10] = header_len.to_bytes(2, "little")
    header[10:12] = (len(payload) + 1).to_bytes(2, "little")
    header[29] = ldid
    descriptors = bytearray()
    for raw_name in field_names:
        if len(raw_name) > 11:
            raise ValueError("DBF field names are at most 11 bytes")
        descriptor = bytearray(32)
        descriptor[: len(raw_name)] = raw_name
        descriptor[11] = ord("C")
        descriptor[16] = 20
        descriptors += descriptor
    return bytes(header + descriptors + b"\x0d") + payload


def legacy_repair_dbf_bytes(original):
    """Pre-optimization repair_dbf algorithm, kept here as the parity oracle."""
    data = bytearray(original)
    header_len = int.from_bytes(data[8:10], "little")
    changed = []
    pos = 32
    while pos < header_len and data[pos] != 0x0D:
        name_raw = bytes(data[pos : pos + 11])
        nul = name_raw.find(b"\x00")
        nb = name_raw[:nul] if nul >= 0 else name_raw
        try:
            nb.decode("utf-8")
        except UnicodeDecodeError as e:
            fixed = bytearray(nb)
            fixed[e.start :] = b"_" * (len(nb) - e.start)
            for _ in range(12):
                try:
                    bytes(fixed).decode("utf-8")
                    break
                except UnicodeDecodeError as e2:
                    fixed[e2.start] = ord("_")
            data[pos : pos + len(nb)] = bytes(fixed)
            changed.append((nb.hex(), bytes(fixed).decode("utf-8", "replace")))
        pos += 32
    return bytes(data), changed


@contextmanager
def fake_pypinyin():
    module = types.ModuleType("pypinyin")
    syllables = {
        "上": "shang",
        "海": "hai",
        "村": "cun",
        "界": "jie",
        "社": "she",
        "区": "qu",
    }

    def lazy_pinyin(text):
        return [syllables.get(c, c) for c in text]

    module.lazy_pinyin = lazy_pinyin
    previous = sys.modules.get("pypinyin")
    sys.modules["pypinyin"] = module
    try:
        yield
    finally:
        if previous is None:
            sys.modules.pop("pypinyin", None)
        else:
            sys.modules["pypinyin"] = previous


class StdlibImportTests(unittest.TestCase):
    def test_module_imports_when_gis_packages_are_unavailable(self):
        code = """
import sys
BLOCKED = {"geopandas", "pyarrow", "pyogrio", "pypinyin", "shapely", "numpy"}
class Blocker:
    def find_module(self, fullname, path=None):
        if fullname.split(".")[0] in BLOCKED:
            raise ImportError(fullname)
        return None
sys.meta_path.insert(0, Blocker())
import export_geoparquet
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=TOOLS_DIR,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class RepairDbfTests(unittest.TestCase):
    def test_matches_legacy_algorithm_byte_for_byte(self):
        cases = (
            [b"abc\xe6\x9d", b"NAME"],
            [b"\xe6\x89\x80\xe5\xb1\x9e\xe8\xa1\x97\xe9", b"valid"],
            [b"bad\xffname", "村庄".encode("utf-8")],
            [b"valid", b"\xe9"],
        )
        for field_names in cases:
            with self.subTest(field_names=field_names), tempfile.TemporaryDirectory() as td:
                original = make_dbf(field_names)
                expected, expected_changed = legacy_repair_dbf_bytes(original)
                path = Path(td) / "input.dbf"
                path.write_bytes(original)

                changed = repair_dbf(path)

                self.assertEqual(changed, expected_changed)
                self.assertEqual(path.read_bytes(), expected)
                self.assertEqual(len(path.read_bytes()), len(original))

    def test_only_header_bytes_change_and_ldid_is_preserved(self):
        ldid = 0x7A
        original = make_dbf([b"abc\xe6\x9d", b"NAME"], payload=bytes(range(256)), ldid=ldid)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "input.dbf"
            path.write_bytes(original)
            repair_dbf(path)
            repaired = path.read_bytes()

        differing_offsets = [i for i, pair in enumerate(zip(original, repaired)) if pair[0] != pair[1]]
        self.assertEqual(differing_offsets, [35, 36])
        self.assertEqual(repaired[29], ldid)
        header_len = int.from_bytes(original[8:10], "little")
        self.assertEqual(repaired[header_len:], original[header_len:])

    def test_clean_dbf_is_unchanged(self):
        original = make_dbf([b"NAME", "村庄".encode("utf-8")])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "clean.dbf"
            path.write_bytes(original)
            self.assertEqual(repair_dbf(path), [])
            self.assertEqual(path.read_bytes(), original)

    def test_clean_readonly_dbf_does_not_need_write_access(self):
        original = make_dbf([b"NAME", "村庄".encode("utf-8")])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "clean.dbf"
            path.write_bytes(original)
            path.chmod(0o444)
            try:
                self.assertEqual(repair_dbf(path), [])
            finally:
                path.chmod(0o644)
            self.assertEqual(path.read_bytes(), original)

    def test_large_file_repair_stays_header_sized_in_memory(self):
        original = make_dbf([b"abc\xe6\x9d"], payload=b"x")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "large.dbf"
            path.write_bytes(original)
            with open(path, "ab") as f:
                f.truncate(50 * 1024 * 1024)

            tracemalloc.start()
            changed = repair_dbf(path)
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()

        self.assertEqual(changed, [("616263e69d", "abc__")])
        self.assertLess(peak, 64 * 1024)


class Sha256Tests(unittest.TestCase):
    def test_matches_hashlib_and_accepts_legacy_chunk_argument(self):
        payload = bytes(range(256)) * 1000
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "input.bin"
            path.write_bytes(payload)
            expected = hashlib.sha256(payload).hexdigest()
            self.assertEqual(sha256sum(path), expected)
            self.assertEqual(sha256sum(path, chunk=1 << 26), expected)

    def test_large_file_hash_peak_memory_stays_below_one_mb(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sparse.bin"
            with open(path, "wb") as f:
                f.truncate(70 * 1024 * 1024)
            with open(path, "rb") as f:
                expected = hashlib.file_digest(f, "sha256").hexdigest()

            tracemalloc.start()
            digest = sha256sum(path)
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()

        self.assertEqual(digest, expected)
        self.assertLess(peak, 1_000_000)


class ArchiveHelperTests(unittest.TestCase):
    def test_fixname_recovers_utf8_and_gbk_cp437_mangled_names(self):
        for encoding in ("utf-8", "gbk"):
            with self.subTest(encoding=encoding):
                original = "上海村界"
                mangled = original.encode(encoding).decode("cp437")
                self.assertEqual(fixname(mangled), original)

    def test_safe_target_accepts_nested_paths_and_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(safe_target(root, "nested/file.shp"), (root / "nested/file.shp").resolve())
            for unsafe in ("../evil.shp", "/etc/passwd"):
                with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                    safe_target(root, unsafe)

    def write_zip(self, path, entries):
        with zipfile.ZipFile(path, "w") as z:
            for name, payload in entries.items():
                z.writestr(name, payload)

    def test_extract_zip_extracts_shapefiles_atomically(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            zpath = root / "village-boundaries-test.zip"
            self.write_zip(
                zpath,
                {
                    "nested/a.shp": b"shp-a",
                    "nested/a.dbf": b"dbf-a",
                    "nested/b.shp": b"shp-b",
                    "nested/readme.txt": b"text",
                },
            )
            ext_root = root / "extract"
            ext_root.mkdir()

            prov, shps = extract_zip(zpath, ext_root)

            self.assertEqual(prov, "test")
            self.assertEqual([p.name for p in shps], ["a.shp", "b.shp"])
            self.assertEqual((ext_root / "test/nested/a.dbf").read_bytes(), b"dbf-a")
            self.assertFalse((ext_root / "test.partial").exists())

    def test_extract_zip_rejects_unsafe_member_without_complete_destination(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            zpath = root / "village-boundaries-test.zip"
            self.write_zip(zpath, {"../evil.shp": b"evil"})
            ext_root = root / "extract"
            ext_root.mkdir()

            with self.assertRaises(ValueError):
                extract_zip(zpath, ext_root)
            self.assertFalse((ext_root / "test").exists())

    def test_extract_zips_preserves_input_order_when_parallel(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            zpaths = []
            for prov in ("zeta", "alpha", "beta"):
                zpath = root / f"village-boundaries-{prov}.zip"
                self.write_zip(zpath, {f"{prov}.shp": b"shp"})
                zpaths.append(zpath)
            ext_root = root / "extract"
            ext_root.mkdir()

            results = extract_zips(zpaths, ext_root, workers=3)

            self.assertEqual([prov for prov, _ in results], ["zeta", "alpha", "beta"])
            self.assertEqual([[p.name for p in shps] for _, shps in results], [["zeta.shp"], ["alpha.shp"], ["beta.shp"]])


class ConversionHelperTests(unittest.TestCase):
    def test_ascii_name_uses_single_nonalnum_replacement_pass(self):
        with fake_pypinyin():
            self.assertEqual(ascii_name("2上海村社区界-WGS84"), "2shanghaicunshequjie-wgs84")
            self.assertEqual(ascii_name("a---b"), "a-b")

    def test_duplicate_stems_counts_only_repeated_shapefile_stems(self):
        shps = [
            Path("one/a.shp"),
            Path("two/a.shp"),
            Path("one/b.shp"),
            Path("one/c.shp"),
            Path("two/c.shp"),
            Path("three/c.shp"),
        ]
        self.assertEqual(duplicate_stems(shps), frozenset({"a", "c"}))

    def test_resolve_output_name_disambiguates_only_duplicate_stems(self):
        with fake_pypinyin():
            unique = resolve_output_name("prov", Path("WGS84/上海村界.shp"), frozenset())
            duplicate = resolve_output_name("prov", Path("WGS84/上海村界.shp"), frozenset({"上海村界"}))
        self.assertEqual(unique, "prov__shanghaicunjie.parquet")
        self.assertEqual(duplicate, "prov__shanghaicunjie-wgs84.parquet")

    def test_recover_gbk_columns_reverses_double_decoding_and_skips_geometry(self):
        mangled = "村庄".encode("utf-8").decode("gbk")
        columns = [mangled, "NAME", "geometry", "𝒳"]
        recovered = recover_gbk_columns(columns, "geometry")
        self.assertEqual(recovered[mangled], "村庄")
        self.assertEqual(recovered["NAME"], "NAME")
        self.assertNotIn("geometry", recovered)
        self.assertNotIn("𝒳", recovered)


class DedupeColumnsTests(unittest.TestCase):
    def test_suffixes_do_not_collide_with_source_columns(self):
        for columns in (
            ["name", "name", "name_2"],
            ["name", "name_2", "name"],
        ):
            with self.subTest(columns=columns):
                result = dedupe_columns(columns)
                self.assertEqual(len(result), len(set(result)))
                self.assertEqual(result[columns.index("name_2")], "name_2")

    def test_existing_names_and_ordinary_duplicates_keep_their_order(self):
        cases = (
            ([], []),
            (["name", "geometry"], ["name", "geometry"]),
            (["name", "name", "name"], ["name", "name_2", "name_3"]),
            (
                ["name", "name", "name_2", "name_2", "name_3"],
                ["name", "name_4", "name_2", "name_2_2", "name_3"],
            ),
            (["村名", "村名", "村名_2"], ["村名", "村名_3", "村名_2"]),
        )
        for columns, expected in cases:
            with self.subTest(columns=columns):
                self.assertEqual(dedupe_columns(columns), expected)


if __name__ == "__main__":
    unittest.main()
