# GeoParquet 下载 / GeoParquet Downloads

[中文](#中文) | [English](#english)

---

## 中文

自 `v2026.06` 起，除原始 Shapefile 外，[GitHub Release](https://github.com/thedavidweng/china-village-boundaries/releases/tag/v2026.06) 同时发布 **GeoParquet** 格式的可选下载。**Shapefile 仍是唯一的权威数据源，GeoParquet 仅为便利性格式，未对几何、属性或 CRS 做任何修改。**

### 文件说明

- 每个源 Shapefile 对应一个 `.parquet` 文件，命名为 `<省份>__<拼音名称>.parquet`（Release 资产名仅支持 ASCII；原始中文名见 `manifest.json` 的 `source_shapefile_stem` 字段）
- **GeoParquet spec 1.1.0**（含 covering bbox 元数据），WKB 几何，EPSG:4326
- ZSTD 压缩（level 15），每个行组（row group）最多 100,000 条要素
- 行按 Hilbert 曲线空间排序，空间范围查询更快
- `manifest.json`：机器可读清单，含每个文件的 SHA256、字节数、要素数、行组数、几何类型、列名、生成器版本和源 Shapefile 对照

### 校验下载

```bash
# 下载 manifest.json 后：
sha256sum -c <(python3 -c "
import json
for a in json.load(open('manifest.json'))['artifacts']:
    print(a['sha256'], a['file'])
")
```

### 使用示例

**DuckDB**（无需解压，可直接远程查询）：

```sql
INSTALL spatial; LOAD spatial;
-- 本地文件
SELECT count(*) FROM read_parquet('shandong__shandongcunbianjie.parquet');
-- 直接查询 Release 资产（httpfs）
INSTALL httpfs; LOAD httpfs;
SELECT * FROM read_parquet('https://github.com/thedavidweng/china-village-boundaries/releases/download/v2026.06/beijing__beijingcunjie.parquet') LIMIT 5;
```

**QGIS**：直接拖入 `.parquet` 文件（QGIS 3.32+ 原生支持 GeoParquet）。

**Python (GeoPandas)**：

```python
import geopandas as gpd
gdf = gpd.read_parquet("beijing__beijingcunjie.parquet")
```

### 基准测试（v2026.06）

| 指标 | Shapefile (zip) | GeoParquet |
|---|---|---|
| 总下载体积 | 8.14 GB | 6.26 GB（约 0.77×） |
| 解压后 .shp/.dbf/.shx | 13.4 GB | —（无需解压） |
| 中心 50% 范围查询（山东，85,879 要素） | 见 `benchmark.json` | 见 `benchmark.json` |

完整的体积、转换时间和空间查询计时见 Release 中的 `benchmark.json`。除体积外，GeoParquet 的主要优势在于：免解压即用、DuckDB/httpfs 远程原地查询、列式读取（只读需要的列）、无 Shapefile 编码/字段截断问题。

### 已知序列化差异（与源 Shapefile 相比）

1. **列名去重**：部分源 DBF 因 11 字节截断产生重名字段；Parquet 不允许重名列，重名列以 `_2`、`_3` 后缀区分（值不受影响）。后缀会跳过已存在的列名，保留原始列名不变。
2. **截断字段名修复**：UTF-8 中文字段名在 11 字节处截断多字节字符时，末尾不完整字节替换为 `_`（否则严格 UTF-8 读取器无法解码）。
3. **混合编码数据集**（河北、河南、陕西及部分广东/海南数据）：字段值为 GBK，导出时按 GBK 正确解码；其中非 ASCII 字段名尽可能从双重解码中还原，截断不可还原的部分以 `�` 标记。这与源 Shapefile 在任何单一编码下读取的结果一致或更好。
4. 几何、属性值、NULL、CRS（EPSG:4326）均未做修改；要素总数 875,140 与源一致（逐文件计数验证见 `validation.json`）。

### 复现方法

```bash
pip install "geopandas==1.2.1" "pyarrow==26.0.1" "pyogrio==0.11.1" pypinyin
# 将 release 的 village-boundaries-*.zip 下载到 ./src，然后：
python3 tools/export_geoparquet.py --src src --out out --manifest manifest.json
```

脚本见 [tools/export_geoparquet.py](tools/export_geoparquet.py)。生成的 `manifest.json` 中 SHA256 可与发布版本逐一核对。注意：Hilbert 排序依赖浮点计算，跨平台/跨版本行序理论上可能存在极小差异，但几何与属性内容完全一致。

### 版权与出处

GeoParquet 文件派生自同一数据集的 Shapefile，适用与原始数据完全相同的权利限制和出处说明（见 README「使用限制」）：版权/授权状态不明确，建议仅用于个人研究、学术分析和 GIS 学习。

---

## English

Starting with `v2026.06`, the [GitHub Release](https://github.com/thedavidweng/china-village-boundaries/releases/tag/v2026.06) publishes optional **GeoParquet** downloads alongside the original Shapefiles. **The Shapefiles remain the canonical source; GeoParquet is a convenience format only — no geometry, attribute or CRS modification was applied.**

### Files

- One `.parquet` per source Shapefile, named `<province>__<pinyin-name>.parquet` (release asset names are ASCII-only; the original Chinese stem is in `manifest.json` as `source_shapefile_stem`)
- **GeoParquet spec 1.1.0** with covering bbox metadata, WKB geometry, EPSG:4326
- ZSTD compression (level 15), up to 100,000 features per row group
- Rows spatially sorted by Hilbert curve distance
- `manifest.json`: machine-readable manifest with SHA256, bytes, feature counts, row groups, geometry types, columns, generator versions and source Shapefile mapping

### Verifying downloads

```bash
sha256sum -c <(python3 -c "
import json
for a in json.load(open('manifest.json'))['artifacts']:
    print(a['sha256'], a['file'])
")
```

### Usage

**DuckDB** (no unzip needed; can query in place over HTTP):

```sql
INSTALL spatial; LOAD spatial;
SELECT count(*) FROM read_parquet('shandong__shandongcunbianjie.parquet');
-- remote, direct from the release:
INSTALL httpfs; LOAD httpfs;
SELECT * FROM read_parquet('https://github.com/thedavidweng/china-village-boundaries/releases/download/v2026.06/beijing__beijingcunjie.parquet') LIMIT 5;
```

**QGIS**: drag the `.parquet` file in (native GeoParquet support since QGIS 3.32).

**Python (GeoPandas)**:

```python
import geopandas as gpd
gdf = gpd.read_parquet("beijing__beijingcunjie.parquet")
```

### Benchmarks (v2026.06)

| Metric | Shapefile (zip) | GeoParquet |
|---|---|---|
| Total download size | 8.14 GB | 6.26 GB (~0.77×) |
| Unzipped .shp/.dbf/.shx | 13.4 GB | — (no unzip step) |

See `benchmark.json` in the release for full size, conversion-time and spatial-query timings. Beyond size, the main benefits are: no unzip step, remote in-place queries via DuckDB/httpfs, columnar reads, and no Shapefile encoding/truncation pitfalls.

### Documented serialization differences vs. source Shapefiles

1. **Duplicate column names**: some source DBFs have duplicate field names caused by the 11-byte truncation limit; Parquet forbids duplicates, so repeats are suffixed `_2`, `_3` (values unaffected). Suffixes skip existing column names so original names remain unchanged.
2. **Truncated field names**: where a multi-byte UTF-8 character is cut at the 11-byte DBF limit, trailing incomplete bytes are replaced with `_` (strict UTF-8 readers cannot decode them otherwise).
3. **Mixed-encoding datasets** (Hebei, Henan, Shaanxi and parts of Guangdong/Hainan): GBK attribute values are correctly decoded as GBK; non-ASCII field names are recovered from the double decoding where possible, with unrecoverable truncations marked `�`.
4. Geometry, attribute values, NULLs and CRS (EPSG:4326) are unmodified; the total feature count 875,140 matches the source exactly (per-file verification in `validation.json`).

### Reproducing

```bash
pip install "geopandas==1.2.1" "pyarrow==26.0.1" "pyogrio==0.11.1" pypinyin
# download the release's village-boundaries-*.zip into ./src, then:
python3 tools/export_geoparquet.py --src src --out out --manifest manifest.json
```

See [tools/export_geoparquet.py](tools/export_geoparquet.py). Note: Hilbert ordering depends on floating-point math, so row order may theoretically vary slightly across platforms/versions; geometry and attribute content is identical.

### Rights and provenance

The GeoParquet files are derived from the same dataset's Shapefiles and carry exactly the same rights caveats and provenance statements as the original data (see the README "Usage Restrictions"): copyright/license status unclear; recommended for personal research, academic analysis and GIS learning only.
