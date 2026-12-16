# OME-\* Format Support (OME-TIFF, OME-Zarr)

- Scope: `application/backend/` (primary), `application/ui/` (separate workstream), `libraries/getitune/` (no change)
- Supersedes: nothing
- Related docs: [`entities.md`](entities.md), [`dataset.md`](dataset.md), [`migration-guidelines.md`](migration-guidelines.md)

---

## 1. Context

Geti currently models a dataset as flat 2D media: `Image` (one file, one annotation set) and `Video` (one file,
annotations on lazily-created `VideoFrame` rows). Bio-imaging and industrial inspection users work with **OME-TIFF**:
a multi-dimensional XYCZT container with an embedded OME-XML description, optional multi-resolution pyramid, optional
BigTIFF (>4 GB) encoding, and optional multi-file (companion) layout.

We want to support OME-TIFF end to end - upload, annotate, train, quantize, predict, export - and we want the same
design to absorb **OME-Zarr (NGFF)** later without a schema migration or an API break. OME-Zarr shares the OME data
model but is a chunked directory store that is routinely read remotely from object storage, so it is the forcing
function for cloud scalability.

### Requirements addressed

1. Upload OME-TIFF (single- and multi-file, classic and BigTIFF) within configured upload/storage limits.
2. Parse OME-XML and use it to interpret dimensions and organization. X, Y and C are mandatory; Z and T optional;
   other axes ignored.
3. Navigate XYCZT in the annotator: Z as a slider, T as a timeline, C as configurable per-channel color + display
   window, pyramid used for efficient zoom.
4. Annotate labels/boxes/polygons on individual XYC frames (i.e. per `(Z, T)`).
5. Train all available models on datasets containing annotated OME-TIFF images.
6. Quantize trained models.
7. Predict on other OME-TIFF images.
8. Export models for inference outside Geti.

---

## 2. Decision drivers

- **Reuse the video-frame mechanism.** `MediaDB` already models a container plus lazily-created leaf rows
  (`video_id` + `frame_index`, with `UniqueConstraint("video_id", "frame_index")`), and `DatasetItemDB.id` is an FK to
  `media.id`. Annotations, views, revisions, training, evaluation and export all hang off that. Anything that fits this
  shape is free downstream.
- **No breaking API changes.** The UI contract must stay stable; everything is additive.
- **Cloud-ready, not cloud-now.** Do not build remote storage today. Do isolate every assumption that would block it
  behind one abstraction.
- **No library changes.** `getitune` must not learn about OME.

### Rejected alternatives

| Alternative                                            | Why rejected                                                                                                                                                                     |
| ------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| New `ome_media` table parallel to `media`              | Forks every downstream query (`dataset_items`, `dataset_views`, revision export). The whole value of the design is that OME planes _are_ media.                                  |
| Client-side decoding (extend the existing `UTIF` path) | Cannot handle BigTIFF or pyramids; cannot read Zarr at all; and the window/level maths must match training preprocessing exactly, which requires one server-side implementation. |
| Teach `getitune` to read OME                           | Large, couples library to application concerns, violates "do not import from `application/`" in spirit. Backend materializes plain PNGs instead.                                 |

---

## 3. Decision

### 3.1 Domain model

| OME concept                                 | Geti entity                                                                                   |
| ------------------------------------------- | --------------------------------------------------------------------------------------------- |
| An uploaded OME-TIFF / OME-Zarr image       | `OmeImage` - one `MediaDB` row, `type = "ome_image"`                                          |
| An annotatable `(Z, T)` plane, all channels | `OmePlane` - one `MediaDB` row, `type = "ome_plane"`, created lazily on first annotation      |
| X, Y                                        | `media.width` / `media.height` (full-resolution level)                                        |
| C                                           | Not a media row. A rendering concern (`OmeChannelView`) and a training-preprocessing concern. |
| Z, T                                        | `ome_plane.z_index` / `t_index`, unique within the parent image                               |
| Pyramid levels                              | Metadata only (`ome_images.pyramid_levels`), never media rows                                 |
| Other axes                                  | Ignored; series 0, index 0 assumed                                                            |

`OmePlane` is to `OmeImage` what `VideoFrame` is to `Video`. Because it is a `MediaDB` row, it automatically
participates in `dataset_items`, `dataset_items_labels`, `dataset_view_items`, dataset revisions, training, evaluation
and prediction with **no changes to those tables**.

### 3.2 New entities

```
OmeImage        - media row (container), type="ome_image"
OmePlane        - media row (leaf),      type="ome_plane", parent_id -> OmeImage
OmeImageInfo    - 1:1 with OmeImage; OME-XML-derived structure (new table)
OmeChannelView  - 1:1 with OmeImage; user display settings (new table)
MediaStorage    - value object, not persisted; abstracts "where the bytes are"
Region          - value object; a pixel rectangle in coordinates of a pyramid level
OmeReader       - format-specific opener/prober; one implementation per container format
OmeImageHandle  - scoped, open-image interface for metadata and pixel-region reads; not persisted
```

### 3.3 Storage abstraction (the cloud-scalability hinge)

`MediaService.get_media_binary_path()` returns a `Path` to a single movable file. That assumption breaks for multi-file
OME-TIFF _today_ and for Zarr _tomorrow_. Replace it (additively - keep the old method for images/videos) with:

```python
@dataclass(frozen=True)
class MediaStorage:
    """Where a media's bytes live. A single file, a directory of files, or (later) a remote store."""

    root: Path                 # later: a URI + an fsspec-style filesystem
    entrypoint: Path | None    # companion .ome / .zattrs; None for single-file media

    @property
    def is_directory(self) -> bool:
        return self.entrypoint is not None
```

Everything that reads, sizes, moves or deletes media bytes goes through this. The remote case is then a change to one
dataclass and its factory, not to twenty call sites.

### 3.4 Reader abstraction

```python
class OmeImageHandle(Protocol):
    """An open image. Metadata is parsed once; reads are lazy."""

    info: OmeImageInfo

    def read_region(
        self,
        *,
        level: int = 0,
        region: Region | None = None,  # None means the full image at this level
        z: int = 0,
        t: int = 0,
        channels: Sequence[int] | None = None,  # None means all channels
        output_size: tuple[int, int] | None = None,  # Optional downsampled (width, height)
    ) -> np.ndarray: ...

    def close(self) -> None: ...
    def __enter__(self) -> "OmeImageHandle": ...
    def __exit__(self, *exc) -> None: ...


class OmeReader(Protocol):
    """One implementation per container format: OmeTiffReader now, OmeZarrReader later."""

    def probe(self, storage: MediaStorage) -> bool: ...
    def open(self, storage: MediaStorage, series: int = 0) -> OmeImageHandle: ...
```

The handle is the core pixel-access abstraction: it returns a `(C, H, W)` array in the requested channel order and
normalizes on-disk axis order. A full plane is `read_region(region=None, z=..., t=...)`; a crop is a `Region` at the
requested pyramid level. Regions use level-local pixel coordinates; implementations may use native tiles/chunks
internally. The API exposes full-plane rendering in v1; if partial rendering is later needed, it should extend the
existing render endpoint. Handles own any open file/store resources and must be closed (preferably with a context
manager).

The reader only identifies and opens a format. `open()` parses metadata once and exposes it as `handle.info`; ingest
persists that metadata before closing the handle. Reader selection uses `probe(storage)` rather than trusting
`media.format`, which may only describe the filename extension. `OmeTiffReader` is backed by `tifffile` (with lazy
region reads); an OME-Zarr reader can implement the same handle contract later. Windowing, RGB projection, caching,
thumbnailing and training-set materialization all live _above_ this protocol and are written once.

The backend installs `tifffile[codecs]` for compressed pixels (including LZW and JPEG), and `zarr` for TIFF-backed
region selection. PyInstaller bundles Zarr, Numcodecs and the TIFF codec modules/native libraries alongside the reader.
Region reads group channel selections by TIFF page, expose each page through `page.aszarr(maxworkers=1)`, and use
Zarr orthogonal indexing for crops and sampling. No conversion to OME-Zarr or custom strip/tile traversal is needed.
Only intersecting strips/tiles are decoded, once per selection even for duplicate channels; requested channel order
is preserved. With `output_size`, indexing samples an evenly spaced nearest-pixel grid without allocating a full plane.
Before opening a page's Zarr adapter, its TIFF chunk dimensions and encoded byte counts are checked against a
configurable per-segment limit (`OME_MAX_SEGMENT_BYTES`, default **256 MiB**). This accommodates common untiled
single-strip microscopy TIFFs (e.g. `6000×6000` `uint16` ≈ 72 MiB) while still rejecting pathological oversized
segments before pixel access. This bound is independent of the upload-size limit; ingest rejects images exceeding it
with 422 and restores the upload. On primary TIFF pages, open per-page Zarr stores are reused across strips via a
bounded per-handle LRU cache (32 stores) and closed when the handle closes; companion-file pages open and close their
Zarr store per read so companion file handles do not accumulate.

The reader checks that the OME pixel type agrees with the TIFF series dtype before exposing metadata or pixels.
Unsupported OME types and mismatches raise `InvalidImageError`; byte order does not change pixel-type compatibility.

`OmeTiffReader` validates companion file references before discovering TIFF series. For directory-backed
`MediaStorage`, the entrypoint and all referenced files must resolve within the storage root, including after
following symlinks. References may use subdirectories or `..` only if they remain within that root. Single-file
storage permits self-references but rejects references to other files, including siblings. Companion metadata is
validated transitively, and violations raise `InvalidImageError` before an out-of-storage TIFF is opened.

### 3.5 Rendering

Rendering is **server-side**. A plane is rendered by:

1. Resolving the requested pyramid `level` (an explicit query parameter, §5.4) against `ome_images.pyramid_levels`.
2. Reading the enabled channels at that level.
3. Applying per-channel window/level: `v <= min -> 0`, `v >= max -> 255`, linear between.
4. Compositing enabled channels additively using their assigned hex colors, clamping the RGB result to 0-255.

Display settings are separate from the immutable RGB/grayscale training projection persisted at ingest as
`channel_projection`.

#### 3.5.1 Server-side display render cache

To keep interactive slider scrubbing, channel toggling, viewport panning, and Z/T stepping responsive without writing
rendered artifacts to disk, the backend maintains an app-scoped, thread-safe `OmeRenderCache`:

- **Handle cache** (`OME_HANDLE_CACHE_TTL=30`, `OME_HANDLE_CACHE_CLEANUP_INTERVAL=5`,
  `OME_HANDLE_CACHE_MAX_HANDLES=16`): keeps recently opened `OmeImageHandle` instances alive behind a per-handle
  lock with LRU and idle-TTL eviction so `tifffile.TiffFile`, OME-XML, and primary-page Zarr stores are not rebuilt
  per request. Handles are automatically invalidated if the source file version changes and explicitly closed on
  media or project deletion (ensuring clean deletion on Windows) and on application shutdown.
- **Decoded per-channel pixel cache** (`OME_PIXEL_CACHE_MAX_BYTES=268435456`, 256 MiB default): bounded byte-sized
  LRU cache of read-only 2D raw channel arrays keyed by `(media_id, source_version, z, t, level, output_size, region,
  channel)`. The renderer batches missing channels that share TIFF tiles or Zarr chunks, reserving space for
  independent cache copies. It reads one channel at a time when channels are stored separately or memory is tight.
  Window/color/toggle edits re-composite cached arrays strip-by-strip in `float32` without reading the source;
  enabling an additional channel decodes only that missing channel.
  Planes where a single channel exceeds the per-entry cap (64 MiB) or where the enabled channel set exceeds either
  the pixel cache capacity or the 128 MiB render working allowance bypass the pixel cache and stream directly from
  the TIFF reader.
- **Default channel view cache**: bounded LRU cache keyed by `(media_id, source_version)` so `GET /channel-view`,
  `DELETE /channel-view`, and `304 Not Modified` revalidation do not decode TIFF pixels after the first computation.

_Measured impact — reproducible via `just bench-ome -- --size 4096 --runs 5` from `application/backend/`
(`tests/benchmarks/bench_ome_rendering.py`; deterministic synthetic fluorescence OME-TIFF `4096×4096`, C=4, Z=4,
`uint16`, `256×256` tiled zlib, 362.6 MiB on disk; Apple M3 Pro 12-core, 36 GiB RAM, Python 3.14.6, NumPy 2.4.6,
Pillow 13.0.0, tifffile 2026.11.12, zarr 3.4.2; median latency over 5 GC-isolated warm-cache runs):_

| Scenario                                                 | Uncached (PNG) | Cached (`format=png`) | Cached (`format=jpeg`) | Notes                                                        |
| -------------------------------------------------------- | -------------: | --------------------: | ---------------------: | ------------------------------------------------------------ |
| `304` revalidation (`resolve_render`, no saved view)     |      203.31 ms |               0.27 ms |                0.27 ms | ~753× faster (default view cached)                           |
| Full 4K slider scrub (`4096×4096`, 3 ch)                 |      955.75 ms |             686.15 ms |              514.96 ms | TTFB: 60.9 ms uncached / 42.1 ms cached; JPEG 343 KiB        |
| Full 4K enable 4th channel (3/4 cached, PNG)             |    1,164.85 ms |           1,036.39 ms |                      — | Only 1 missing channel decoded on cache miss                 |
| Preview `max_size=1024` slider scrub (3 ch)              |      257.23 ms |              48.63 ms |               32.79 ms | 5.3× PNG / 7.8× JPEG (296 KiB payload)                       |
| Native `1024×1024` viewport crop on 4K (`x,y,w,h`, 3 ch) |       62.02 ms |              42.20 ms |               32.02 ms | Full-res deep-zoom without decoding full plane (22 KiB JPEG) |

To reproduce on other hardware or compare commits/real files, run from `application/backend/`:

```bash
just bench-ome -- --size 4096 --runs 5 --output-json baseline.json
just bench-ome -- --size 4096 --runs 5 --compare baseline.json
just bench-ome -- --input /path/to/sample.ome.tif --runs 5
```

#### 3.5.2 Render memory budget and strip sizing

Every render must fit a **384 MiB estimated working-memory budget**, whether `max_size`, `region`, or neither is
supplied. When a plane bypasses the pixel cache, rendering reads and composites horizontal strips in `float32`
(falling back to `float64` for 32-bit/64-bit/extreme-range inputs), then streams vectorized PNG chunks incrementally
(`compress_level=1` for display renders, default `6` for training materialization) via `StreamingResponse`, or
encodes a buffered JPEG when `format=jpeg`. Downsampled strips select from one global nearest-pixel grid (over the
full level or the requested `region`), preserving the pixels and aspect ratio of whole-plane sampling without seams.

For `uint16` strips with at least 131,072 pixels per channel, display rendering and training projection reuse a
lookup table computed with the same clipping and scaling as smaller strips. Each process caches up to 16 tables
of 64 KiB each (1 MiB total), keyed only by the window bounds. These tables contain no image data.

The estimate reserves 256 MiB for TIFF decoding, leaving 128 MiB of working memory:

- **Streamed PNG (`format=png`):** no full-image PNG buffer is reserved because compressed `IDAT` chunks are streamed
  directly to the HTTP response as each strip completes. Output area is capped at **64 MiPx** (`8192×8192` pixels)
  to keep per-request CPU time bounded.
- **Buffered JPEG (`format=jpeg`):** Pillow encodes the full RGB frame in memory, so `4 * W * H` bytes (3-byte RGB
  buffer + encoder scratch) are deducted from the 128 MiB working allowance before strip sizing.

Each strip is charged 64 bytes per pixel for `float32` compositing/temporary arrays and 16 bytes per pixel per
enabled source channel. Strip height is capped at 256 rows and a target of 1,048,576 pixels (minimum 1 row when
memory permits). For native-resolution renders (`max_size` omitted), the strip height is aligned down to a multiple
or divisor of the TIFF tile/strip height (`chunk_height`) so tiles are not decoded repeatedly across strip
boundaries.

Checks run before pixel decoding; outputs that exceed the budget return 422 with guidance to reduce `max_size`,
choose a lower-resolution pyramid level, or pass a level-local region (`x`, `y`, `w`, `h`). Oversized dimensions are
rejected before sampling defaults, and direct service rendering rechecks the budget before reading pixels. There is
no automatic downsampling. The 16384-pixel side limit alone does not guarantee acceptance; area and enabled channel
count also matter. This is a conservative per-render estimate, not a process-wide or concurrent-request memory
limit. The incremental PNG writer's unfiltered scanlines can be larger than Pillow-encoded PNGs even though decoded
pixels match.

For output width `W`, output height `H` and enabled channel count `C`, the implementation calculates:

```text
# Streaming PNG rejects W * H > 67,108,864 (64 MiPx = 8192 x 8192)
available    = 384 MiB - 256 MiB                  # 128 MiB working allowance for streamed PNG
             - (4 * W * H if format == "jpeg" else 0)
row_bytes    = W * (64 + 16 * C)                  # float32 compositing and source-array estimate
strip_height = min(H, 256, max(1, floor(1048576 / W)), floor(available / row_bytes))
# Native-resolution renders align strip_height to the TIFF tile/strip height (chunk_height)
```

A `strip_height` below one (or `W * H > 64 MiPx` for PNG) rejects the request before full-resolution pixel access.
For **4096 x 4096 output with three or four enabled channels** (`format=png`), the budget produces the full
**256-row strip** (aligned 1:1 with `256×256` TIFF tiles — 16 strips total), lifting the full-render ceiling from
~22 MiPx to 64 MiPx (`8192×8192`) without increasing RAM.

```mermaid
flowchart TB
    Input["4K Square: 4096 x 4096<br/>3 enabled channels (streamed PNG)"]

    subgraph Budget["384 MiB estimated per-render budget - 4K example"]
        direction LR
        Decode["Decoder reserve<br/>256 MiB"]
        Remaining["Strip working allowance<br/>128 MiB (streamed, no PNG buffer reserve)"]
    end

    Input --> Remaining
    Decode --> Remaining
    Remaining --> Row["Estimated row size<br/>4096 x 112 B = 0.4375 MiB"]
    Row --> Limits["Smallest row limit wins<br/>Image: 4096; row cap: 256<br/>Pixel cap: 256; memory: 292"]
    Limits --> Strip["256 rows x 4096 pixels (tile-aligned)<br/>1,048,576 pixels; 112 MiB"]
    Strip --> Total["Total estimate: 368 MiB<br/>Fits the 384 MiB budget"]

    classDef input fill:#e0f2fe,stroke:#0369a1,color:#0c4a6e;
    classDef reserved fill:#fef3c7,stroke:#b45309,color:#78350f;
    classDef working fill:#dcfce7,stroke:#15803d,color:#14532d;
    class Input input;
    class Decode reserved;
    class Remaining,Row,Limits,Strip,Total working;
```

The decoder reserve is fixed in this estimate. For `format=jpeg`, the `4 * W * H` buffer allowance scales with output
area; more enabled channels increase `row_bytes`. Source and `float32` RGB arrays are always strip-sized.

#### 3.5.3 Request lifecycle and streamed strip memory

Rendering first checks whether the output dimensions fit the estimated memory budget, then resolves the display
settings (using the default-view cache when no view is saved) and checks again with the enabled channel count.
Only after these checks can browser-cache revalidation return `304`.

For a new `image/png` response, the router primes the chunk generator (`next(chunks)`) before committing HTTP `200`
headers. Because `iter_png_chunks` withholds the PNG signature and `IHDR` until the first strip is read, validated,
and compressed, decode or budget failures still produce a clean HTTP `422`. Once primed, subsequent strips stream
directly over `StreamingResponse` and release source/compositing buffers after each strip; a `finally` handler closes
the generator on completion or client disconnect so cached handle locks are always released.

```mermaid
sequenceDiagram
    actor Client
    participant Render as API / rendering service
    participant TIFF as Cached TIFF handle / pixel cache
    participant PNG as Streaming PNG encoder

    Client->>Render: GET /render (optional x, y, w, h, max_size, format)
    Render->>Render: Validate selection, region, and output dimensions
    Note over Render: max_size does not automatically select a pyramid level
    Render->>Render: Check geometry against memory budget
    break Output geometry cannot fit
        Render-->>Client: 422 - reduce max_size, choose lower level, or pass region (x, y, w, h)
    end
    Render->>Render: Resolve display settings (cached default view) and check budget with enabled channels
    break Enabled channels cannot fit
        Render-->>Client: 422 - reduce output size or enabled channels
    end
    Render->>Render: Compute ETag (includes region and format)
    alt Browser already has the current image
        Render-->>Client: 304 - zero TIFF I/O (default view cached)
    else New image response required
        Render->>Render: Recheck budget and select tile-aligned strip height
        Render->>TIFF: Acquire cached handle / load missing channels
        Render->>PNG: Prime first strip (withholds PNG header until strip 0 succeeds)
        break Strip 0 decode error
            Render-->>Client: 422 - unreadable OME pixels
        end
        PNG-->>Client: 200 image/png (StreamingResponse): PNG header + first IDAT chunk
        loop Remaining strips, top to bottom
            Render->>TIFF: Read or slice cached channel pixels for strip
            Render->>Render: Intensity windowing and additive color blend
            Render-->>PNG: RGB strip (source & compositing temporaries released)
            PNG-->>Client: Compressed IDAT chunk
        end
        PNG-->>Client: Final flushed IDAT + IEND chunks
        Render->>TIFF: Release handle lock (handle stays warm in TTL cache)
    end
```

Concurrent requests have separate strip buffers; per-handle locks serialize reader calls on the same open TIFF
handle while releasing it as soon as streaming finishes (or aborts). The encoder retains only a single strip-sized
scanline buffer alongside the current RGB strip.

#### 3.5.4 Downsampling without strip-boundary seams

Processing strips live in **output coordinates**, not TIFF chunk coordinates. The reader first defines the
same global nearest-pixel grid used for a whole-plane read, then selects an `output_region` from that grid.
It does not independently resize each source strip.

The small example below samples eight source rows into five output rows, with an illustrative two-row strip
height. All strips use the same global X sampling grid as well as the indicated Y coordinates.

```mermaid
flowchart LR
    Source["Selected-level TIFF<br/>Source rows 0-7"]
    Grid["Global integer Y grid<br/>linspace(0, 7, 5)<br/>0, 1, 3, 5, 7"]

    subgraph Strips["Slices of the same sampled output - no local resizing"]
        direction TB
        First["Output rows 0-1<br/>y = 0, height = 2<br/>Source rows 0, 1"]
        Second["Output rows 2-3<br/>y = 2, height = 2<br/>Source rows 3, 5"]
        Last["Output row 4<br/>y = 4, height = 1<br/>Source row 7"]
    end

    Writer["Same display settings<br/>Encode rows 0-4 in order<br/>One continuous PNG"]
    Chunks["TIFF chunks have separate boundaries<br/>Repeated decoding is possible"]

    Source --> Grid
    Grid --> First
    Grid --> Second
    Grid --> Last
    First --> Writer
    Second --> Writer
    Last --> Writer
    Source -.-> Chunks

    classDef grid fill:#e0f2fe,stroke:#0369a1,color:#0c4a6e;
    classDef strip fill:#dcfce7,stroke:#15803d,color:#14532d;
    classDef caveat fill:#fef3c7,stroke:#b45309,color:#78350f;
    class Source,Grid grid;
    class First,Second,Last,Writer strip;
    class Chunks caveat;
```

Strip boundaries do not change pixel selection, channel windows or color blending. TIFF chunk alignment can
affect decoding cost, but it does not change the output coordinates or introduce a visual seam.

### 3.6 Training

Training uses a **fixed, deterministic RGB or single-channel grayscale projection** computed once from immutable OME metadata
(§3.6.1), independent of anything the annotator UI does.

A dataset revision materializes **annotated planes only**, rendered to plain PNG into `dataset_revisions/<id>/images/`,
using that fixed projection. The projection actually used is written alongside the revision as a sidecar file,
`dataset_revisions/<id>/ome_channel_projections.json` - the revision's on-disk artifacts are the documented source of
truth for "what did training see", exactly as the rendered PNGs themselves already are. This avoids adding a
revision-scoped settings table or JSON column (§4.4 stays correct: `dataset_revisions` is unchanged), while still
making the preprocessing fully reproducible from what is stored for that revision.

This is exactly how annotated video frames are already handled, which is why requirements 5–8 need no work in `getitune`.

#### 3.6.1 Fixed training channel projection

Computed once, at ingest time, from `handle.info` (`OmeTiffReader.open` parses the OME metadata), `size_c` and the
channel metadata, and stored immutably on `OmeImageDB.channel_projection` (§4.2) - **not** the `OmeChannelView` row, which
only affects rendering for the annotator and can change at any time. Because it's derived solely from already-immutable
OME metadata and persisted once, it's as reproducible as the pixel data itself.

Strategy, in priority order:

1. **`size_c == 3` and no better signal available**: identity mapping, channel `i` → RGB target `i`. Covers the common
   "already RGB" OME-TIFF case.
2. **OME-XML declares `EmissionWavelength` for each channel**: map each channel to the nearest of {red, green, blue} by
   wavelength (e.g. `<500nm` → blue, `500-580nm` → green, `>580nm` → red), picking at most one channel per target and
   preferring the one whose declared `Color` is closest to the target hue if more than one collides. Covers
   fluorescence imaging, the primary OME-TIFF use case and the one place a naive first-three-channels choice would be
   actively wrong (e.g. DAPI/GFP/Cy5 in channel order 0,1,2 vs. 2,0,1).
3. **Fallback, any `size_c` with no wavelength metadata**: first `min(size_c, 3)` channels, in index order, mapped to
   R, G, B; channels beyond index 2 are dropped. `size_c < 3` pads unused targets with zero (black).

The projection is recorded as `{"mode": "rgb", "channels": [{"channel": 2, "target": "red"}, …]}` or
`{"mode": "grayscale", "channel": 0}`. Training always uses the channel's full declared range rather than a user-tuned
display window. Re-ingesting an image applies the policy configured at that time, so refining the strategy later never needs
a migration of its own - only newly-ingested images pick up the change, and each image's revision sidecar records
whichever projection was used for it.

The projection policy is isolated behind `ChannelProjectionStrategy.compute(info)`, injected through the optional
`MediaService(channel_projection_strategy=...)` constructor argument. `MetadataRgbChannelProjectionStrategy` implements
the default rules above; ingest and thumbnail rendering do not choose or implement those rules. A replacement strategy
must deterministically select in-range source channels using only immutable image metadata. RGB projections require
unique source channels and unique `red`, `green` or `blue` targets; grayscale projections select one source channel.
No runtime setting or strategy registry is needed to replace the policy in Python.
The contract returns a typed `RgbProjection` or `GrayscaleProjection`; `SingleChannelGrayscaleProjectionStrategy`
selects one source channel without representing it as an RGB target.

The strategy runs once for each new image. Its output is both passed to thumbnail rendering and persisted unchanged.
Existing images, and later dataset revisions, use the stored projection rather than rerunning whichever strategy is
currently configured. A revision can therefore contain images ingested under different policies; its sidecar records
each image's actual projection, not a single purported strategy version for the entire revision.

Sidecar file structure:

```
// dataset_revisions/<revision_id>/ome_channel_projections.json
{
  "format_version": 1,                  // versions the sidecar schema
  "images": [
    {
      "media_id": "3fae2b1e-....-ome_image_1",
      "container_format": "ome_tiff",
      "size_c": 3,
      "channel_projection": {
        "mode": "rgb",
        "channels": [
          {"channel": 0, "target": "blue"},
          {"channel": 1, "target": "green"},
          {"channel": 2, "target": "red"}
        ]
      }
    },
    {
      "media_id": "9b1caa02-....-ome_image_2",
      "container_format": "ome_zarr",
      "size_c": 5,
      "channel_projection": {
        "mode": "grayscale",
        "channel": 4
      }
    }
  ]
}
```

---

## 4. Schema changes

### 4.1 `MediaDB` - generalize the parent/leaf columns

```python
class MediaDB(BaseID):
    __tablename__ = "media"
    __table_args__ = (
        Index("idx_media_parent_id", "parent_id"),
        UniqueConstraint("parent_id", "frame_index", name="uq_parent_id_frame_index"),
        Index("uq_parent_id_z_index_t_index", "parent_id", "z_index", "t_index", unique=True),
    )
    ...
    # Renamed from video_id. Parent container: a Video for video frames, an OmeImage for OME planes.
    parent_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("media.id", ondelete="CASCADE"), nullable=True, default=None
    )
    # Video frame number; NULL for OME planes.
    frame_index: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    # Plane coordinates, populated only for ome_plane rows.
    z_index: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    t_index: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
```

The `video_id` → `parent_id` rename is the only invasive change. It is a pure DDL rename with no data migration, and it
prevents a second self-FK column being added for every future container type.

**This rename is internal to the ORM/DB layer only.** The public `VideoFrame` (`app/models/media.py`) and
`VideoFrameView` (`app/api/schemas/media.py`) Pydantic models keep their existing `video_id: UUID` field name on the
wire - that is part of the stable API contract and must not change. The risk is not the wire schema, it's the
construction path: both models are currently built with
`VideoFrame.model_validate(db_media, from_attributes=True)`, which resolves `video_id` via
`getattr(db_media, "video_id")`. Once the ORM attribute becomes `parent_id`, that `getattr` silently breaks
(`AttributeError` / missing-field validation error) even though nothing about the public API changed.

Do **not** rely on `from_attributes` auto-mapping for this field after the rename. Instead:

- Construct `VideoFrame`/`VideoFrameView` explicitly for the `video_id` field (e.g.
  `VideoFrame.model_validate({**db_media.__dict__, "video_id": db_media.parent_id}, ...)`, or build the model via
  explicit kwargs), **or**
- Add a `model_validator(mode="before")` on `VideoFrame`/`VideoFrameView` that reads `.parent_id` off an ORM object and
  injects it as `video_id` before the rest of validation runs.

`OmePlane` exposes `ome_image_id: UUID` publicly, mirroring `VideoFrame.video_id`; its domain model explicitly accepts
the ORM's `parent_id` when validating a database row. Plane responses include `z_index` and `t_index`, with level-zero
`width` and `height`, but no `frame_index`. Registering a plane does not extract pixels:
`format = "png"` describes its future materialization format and `size = 0` means no separate plane binary exists yet.

### 4.2 `OmeImageDB` - new table, 1:1 with an `ome_image` media row

```python
class OmeImageDB(Base):
    """OME-XML/NGFF-derived structure of an uploaded OME image."""

    __tablename__ = "ome_images"

    media_id: Mapped[str] = mapped_column(
        Text, ForeignKey("media.id", ondelete="CASCADE"), primary_key=True
    )
    container_format: Mapped[str] = mapped_column(String(20), nullable=False)  # ome_tiff | ome_zarr
    size_x: Mapped[int] = mapped_column(Integer, nullable=False)
    size_y: Mapped[int] = mapped_column(Integer, nullable=False)
    size_z: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    size_c: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    size_t: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Free-form axis string, e.g. "XYCZT". NGFF declares axis order per image, so this is
    # deliberately not constrained to the OME-TIFF permutations.
    dimension_order: Mapped[str] = mapped_column(String(16), nullable=False)
    pixel_type: Mapped[str] = mapped_column(String(20), nullable=False)
    series_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_big_tiff: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # OME-XML format doesn't have a notion of window per channel like OME-Zarr, so window min/max is calculated from the
    # significant bits of the pixel type and stored in `channels[].window` for convenience.
    # [{"index": 0, "name": "DAPI", "color": "#0000ff", "emission_wavelength": 461,
    #   "window": { "min": 0, "max": 65535, "start": 0, "end": 40000 }
    #  }, ...]
    channels: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # Fixed, deterministic RGB/grayscale projection used for training (see §3.6.1). Computed once at ingest
    # time and never mutated; independent of OmeChannelView, which is mutable and display-only.
    # {"mode": "rgb", "channels": [{"channel": 2, "target": "red"}, ...]} or {"mode": "grayscale", "channel": 0}
    channel_projection: Mapped[dict] = mapped_column(
        JSON, nullable=False, default=lambda: {"mode": "rgb", "channels": []}
    )
    # [{"level": 0, "width": 40000, "height": 30000, "scale": [1,1,1,1,1]}, ...]; empty if not pyramidal
    pyramid_levels: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # Multi-file layouts: entrypoint + constituent files, relative to the media root.
    entrypoint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    files: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # Verbatim OME-XML / NGFF attributes, for provenance and re-parsing without touching bytes.
    raw_metadata: Mapped[str | None] = mapped_column(Text, nullable=True)
```

JSON columns for `channels` / `pyramid_levels` / `files` are consistent with the existing treatment of `config_data`,
`training_configuration` and `label_schema_revision`: read as a whole, never queried into. Including `scale` per
pyramid level and leaving `dimension_order` free-form is what lets OME-Zarr land without a migration.

### 4.3 `OmeChannelViewDB` - new table, user display state

```python
class OmeChannelViewDB(Base):
    """Per-image channel colors, visibility and display windows used by the annotator."""

    __tablename__ = "ome_channel_views"

    media_id: Mapped[str] = mapped_column(
        Text, ForeignKey("media.id", ondelete="CASCADE"), primary_key=True
    )
    # [{"channel": 2, "color": "#3B6CFF", "enabled": true, "window_min": 120, "window_max": 4000}, ...]
    settings: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
```

Kept separate from `ome_images` so replacing the view never rewrites structural metadata. An absent row means
"server-computed default": first `min(size_c, 3)` channels enabled, with 1st/99th-percentile contrast from a
maximum 256-pixel-side sample of the lowest pyramid level at mid-Z/mid-T. Constant or entirely non-finite samples
fall back to the declared intensity range. Other channels are returned disabled with their declared ranges.
Colors use OME metadata when available, otherwise a deterministic 12-color cycle starting with RGB (white for a
single-channel image).
Defaults are computed on demand in memory without inserting a channel-view row or writing files. This shape maps 1:1 onto
NGFF `omero.channels[].window` + `.color`, so OME-Zarr reuses it as-is.

**Scope boundary:** this table is display-only (annotator rendering). Training never reads it - see §3.6/§3.6.1 for
the separate, immutable projection used for revision materialization.

### 4.4 Unchanged

`dataset_items`, `dataset_items_labels`, `dataset_views`, `dataset_view_items`, `dataset_revisions`, `model_revisions`,
`model_variants`, `evaluations`, `metric_scores`, `uploads`. This is the measure of whether the design is right.

### 4.5 Migration

One OME Alembic revision:

1. `media.video_id` → `media.parent_id`; rename `idx_media_video_id` and `uq_video_id_frame_index`.
2. Add `media.z_index`, `media.t_index`.
3. Create `ome_images`, `ome_channel_views`.
4. Add the unique `(parent_id, z_index, t_index)` index for OME planes.

SQLite requires `op.batch_alter_table` for (1); follow the existing pattern in `app/alembic/versions/`.
Downgrade is symmetric and lossless as long as no OME media exists; the downgrade must therefore refuse to run if any
`ome_image` row is present.

The rename in (1) is DB/ORM-internal only - see the callout in §4.1. Every `MediaDB.video_id` attribute reference must
become `MediaDB.parent_id` (repositories, filters, services), but the public `video_id` field on `VideoFrame` /
`VideoFrameView` must keep serializing under that name.

Both upgrade and downgrade rebuild `media` with SQLite foreign-key enforcement temporarily disabled outside the
transaction, a savepoint protecting the rebuild, and an explicit integrity check before restoring enforcement.
This preserves existing video frames, dataset items, label links, and dataset-view membership instead of triggering
`ON DELETE CASCADE` when Alembic drops the original table.

---

## 5. API contract

All endpoints are additive under `/api/projects/{project_id}/dataset/media` (except dataset statistics under
`/api/projects/{project_id}/dataset/statistics`). OME-specific endpoints (`/ome`, `/channel-view`, `/render`,
`/planes`) live in `app/api/routers/ome.py`; generic media endpoints stay in `app/api/routers/media.py`. Both
routers share the `Media` OpenAPI tag.

> **Backend internals** (in-memory `OmeRenderCache`, 384 MiB strip-budget math, PNG streaming lifecycle, seam-free
> downsampling, and 4K benchmarks) are documented in **§3.5** so this section stays focused on the HTTP contract
> consumed by the UI.

### Endpoint quick-reference

Paths are relative to `/api/projects/{project_id}/dataset` unless noted.

| Method & Path                               | UI Use Case                                                          | Key Params / Body                                       | Response / MIME                            | Caching                       | Key Errors          |
| ------------------------------------------- | -------------------------------------------------------------------- | ------------------------------------------------------- | ------------------------------------------ | ----------------------------- | ------------------- |
| `POST /media` & `POST /media:from-upload`   | Upload `.ome.tiff`/`.ome.tif`/`.ome.zip`/`.zarr.zip`/`.ome.zarr.zip`/`.zip` | multipart file or `{upload_id, name?}`                  | `201` `OmeImageView`                       | —                             | `413`, `422`        |
| `GET /media`, `GET /media/{id}`             | Gallery cards (`size_z/c/t`, annotated counts)                       | existing pagination/filter params                       | `200` `OmeImageView` / `OmePlaneView`      | —                             | `404`               |
| `GET /statistics`                           | Dataset Statistics dialog                                            | `dataset_view_id?`                                      | `200` `DatasetStatisticsView`              | —                             | `404`               |
| `GET /media/{id}/ome`                       | Annotator open: axes, channels, pyramids                             | `include_raw_metadata=false`                            | `200` `OmeImageMetadata`                   | —                             | `400`, `404`        |
| `GET /media/{id}/channel-view`              | Load saved or auto-contrast channel settings                         | —                                                       | `200` `OmeChannelViewResponse`             | —                             | `400`, `404`        |
| `PUT /media/{id}/channel-view`              | Persist slider/color/toggle edits                                    | `{settings: [...]}`                                     | `200` `OmeChannelViewResponse`             | —                             | `400`, `404`, `422` |
| `DELETE /media/{id}/channel-view`           | Reset channels to server auto-contrast                               | —                                                       | `200` `OmeChannelViewResponse`             | —                             | `400`, `404`        |
| `GET /media/{id}/render`                    | Annotator viewport, Z/T step, live scrub                             | `z`, `t`, `level`, `x/y/w/h`, `max_size`, `format`, `c` | `200` `image/png` or `image/jpeg`          | `ETag` + `304`, varies by `c` | `400`, `404`, `422` |
| `GET /media/{id}/planes`                    | List annotated Z/T planes                                            | `z?`, `t?`, `limit`, `offset`                           | `200` `OmePlanesWithPagination`            | —                             | `400`, `404`        |
| `GET /media/{id}/thumbnail`                 | Gallery thumb (no `z`/`t`) or plane thumb                            | `z?`, `t?` (both required for plane thumb)              | `200` `image/jpeg`                         | `ETag` + `304` (planes)       | `400`, `404`, `422` |
| `GET /media/{id}/binary?raw=true`           | Gallery **Download** original single-file TIFF                       | `raw=true`                                              | `200` `image/tiff` (`FileResponse`)        | —                             | `400`, `404`        |
| `GET\|POST\|DELETE /media/{id}/annotations` | Read, save, or clear plane annotations                               | `z`, `t` (on container) or registered `ome_plane` ID    | `200`/`201` `MediaAnnotations`             | —                             | `400`, `404`        |
| `GET /media/{id}/embeddings`                | SAM auto-segmentation on an OME plane                                | `z`, `t` (on container) or registered `ome_plane` ID    | `200` `application/octet-stream`           | —                             | `400`, `404`, `422` |
| `POST /media:predict`                       | Run model inference on OME plane(s)                                  | `plane_range: {z?, t?}` or registered `ome_plane` ID    | `200` predictions with `z_index`/`t_index` | —                             | `400`, `404`        |

### UI integration flows

1. **Dataset gallery & download**
   - Render gallery badges (`Z · C · T`, `annotated_ome_planes`) directly from `OmeImageView` returned by `GET /media` — **no per-card `/ome` calls needed**.
   - Use `GET /media/{id}/thumbnail` (without `z`/`t`) for the container card thumbnail.
   - Use `GET /media/{id}/binary?raw=true` for **Download**. Note: single-file `.ome.tiff`/`.ome.tif` (`is_multi_file: false`) streams the original TIFF; multi-file `.ome.zip` containers (`is_multi_file: true`) return `400`.
2. **Annotator open & interactive slider / Z-T scrubbing**
   - On open, call `GET /media/{id}/ome` (leave `include_raw_metadata=false` to avoid multi-MB XML payloads) and `GET /media/{id}/channel-view` in parallel.
   - While dragging channel sliders, call `GET /media/{id}/render?z=…&t=…&format=jpeg&max_size=…&c=…` (throttled ~50–100 ms) without calling `PUT /channel-view`.
   - On pointer release / save, call `PUT /media/{id}/channel-view` in the background (or `DELETE /media/{id}/channel-view` to reset to `is_default: true`) and optionally refresh the settled frame with `format=png`.
   - Keep `If-None-Match` enabled on default-view renders (`c` omitted): `304` revalidation hits the in-memory default-view cache (~0.3 ms, zero TIFF I/O).
3. **Deep zoom on large / pyramidal slides**
   - Inspect `pyramid_levels` from `GET /media/{id}/ome` (`level=0` is full resolution `size_x × size_y`; higher `level` indices are lower resolution).
   - Fetch the visible viewport at the chosen pyramid level using level-local `x`, `y`, `w`, `h` on `GET /media/{id}/render` (and `max_size` only when further fitting to the canvas).
   - **Coordinate rule:** `x, y, w, h` on `/render` are in **selected-level pixels**, whereas annotations, SAM prompts, and predictions are always in **level-0 (`size_x × size_y`) pixels**. Scale between the two using `size_x / level.width` and `size_y / level.height`.
4. **Annotations & SAM auto-segmentation**
   - Address any plane (registered or not) via the container ID + `?z=&t=` on `/annotations` and `/embeddings`, or via its `ome_plane` ID once registered.
   - Saving annotations (`POST /annotations?z=&t=`) lazily registers the `ome_plane` row; `GET` on an unregistered plane returns `404` (treat as "no annotations yet").
   - `GET /media/{id}/embeddings?z=&t=` renders the current display view and embeds level-0 `(size_x, size_y)` in safetensors `__metadata__`, so browser SAM click/box prompts stay in level-0 coordinates even on pyramidal slides.

### Status codes & UI handling

| Status | Meaning in OME endpoints                                                                                                                            | Recommended UI handling                                                                                                                     |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `304`  | `If-None-Match` matched current `ETag` (`/render`, plane `/thumbnail`)                                                                              | Reuse cached image bytes.                                                                                                                   |
| `400`  | Unsupported action or bad request (e.g., `/binary` with `raw=false` or multi-file OME, missing `z`/`t`, bad `c`, inference budget exceeded)         | Disable unsupported action or show the server's actionable error message.                                                                   |
| `404`  | Media/project not found, source file missing, or `GET/DELETE /annotations` on an unregistered plane                                                 | For `/annotations`, treat as unannotated; otherwise show not-found state.                                                                   |
| `413`  | Upload or expanded `.ome.zip` exceeds `UPLOAD_MAX_SIZE` or free disk space                                                                          | Show upload size-limit error.                                                                                                               |
| `422`  | Invalid/out-of-range `level`/`z`/`t`/`x,y,w,h`/`max_size`, >64 MiPx or >384 MiB render budget, invalid channel-view payload, or unreadable OME-TIFF | On `/render`, request a lower pyramid `level`, smaller `max_size`, or tighter `x,y,w,h` viewport; on upload/edit, surface validation error. |

### 5.1 Upload

Single-file OME-TIFF needs no new endpoint - the existing `POST /media` and `POST /media:from-upload` work once format
parsing handles compound extensions (`.ome.tiff`). For multi-file layouts:

```http
POST /api/projects/{project_id}/dataset/media:from-upload
Content-Type: application/json

{ "upload_id": "0c2f…", "name": "plate_A01" }

Accepted uploads now additionally include:
  *.ome.tiff / *.ome.tif           single-file OME-TIFF (classic or BigTIFF)
  *.ome.zip                        zipped multi-file OME-TIFF companion set
  *.zarr.zip / *.ome.zarr.zip      zipped OME-Zarr store (NGFF v0.4 / Zarr v2 and v0.5 / Zarr v3)
  *.zip                            zipped OME-TIFF or OME-Zarr archive (container format auto-detected from contents)

201 Created -> MediaView (OmeImageView)
413 -> exceeds configured upload or storage limit
422 -> unsupported extension, malformed archive, or invalid/unreadable OME metadata
```

Both multipart upload and `:from-upload` accept all OME formats listed above.
Compound suffix matching is case-insensitive; `sample.ome.tiff` and `sample.ome.zarr.zip` both have the default name
`sample`, while a plain `sample.tiff` continues to use the ordinary image path. The existing `:from-upload` request
object remains unchanged: `upload_id` identifies a completed upload and `name` optionally overrides its name. Future
remote sources need an additive, discriminated source object rather than replacing this request with an array.

An `.ome.zip` archive preserves its directory layout. The first TIFF with embedded OME-XML in lexicographic path
order is the entrypoint; series 0 is ingested. All referenced companion files must be present inside the extracted
root. An external XML-only companion entrypoint is not supported. A `.zarr.zip` or `.ome.zarr.zip` archive likewise
preserves its directory layout; the shallowest OME-Zarr metadata file (`zarr.json` for NGFF v0.5 / Zarr v3 or
`.zattrs` for NGFF v0.4 / Zarr v2, with `zarr.json` preferred at equal depth) is stored as the entrypoint. Absolute
paths, traversal, links, encrypted members and case-insensitive duplicate paths are rejected. Only the extracted
payload is retained as media storage; the original ZIP is consumed on success.

`UPLOAD_MAX_SIZE` limits both the uploaded bytes and the total expanded archive bytes. Ingest also checks available
disk space; same-filesystem moves reuse the existing upload bytes. Limit violations return 413. Invalid metadata,
unreadable pixels and invalid archives return 422. A failed ingest removes partial payloads and thumbnails, rolls back
its media/metadata rows and restores any moved upload so it can be retried.

The thumbnail uses the lowest pyramid level at `z = size_z // 2`, `t = size_t // 2`, projected through the fixed
training channel projection and declared intensity ranges. It is stored as a 256-by-256 JPEG. No mutable channel-view row
is created during ingest. Large lowest-resolution levels use one downsampled reader call rather than repeated
row reads or allocating the entire plane; intersecting strips and tiles are decoded once within the segment-size bound.

### 5.2 Structure

```http
GET /api/projects/{project_id}/dataset/media/{media_id}/ome?include_raw_metadata=false

200 -> OmeImageMetadata
{
  "container_format": "ome_tiff",
  "size_x": 40000, "size_y": 30000, "size_z": 60, "size_c": 5, "size_t": 1,
  "dimension_order": "XYCZT",
  "pixel_type": "uint16",
  "is_big_tiff": true,
  "channels": [{"index": 0, "name": "DAPI", "color": "#0000ff", "emission_wavelength": 461,
                "emission_wavelength_unit": "nm",
                "window": {"min": 0, "max": 65535, "start": 0, "end": 65535}}, …],
  "pyramid_levels": [{"level": 0, "width": 40000, "height": 30000, "scale": [1,1,1,1,1]}, …],
  "series_index": 0,
  "channel_projection": {"mode": "rgb", "channels": [{"channel": 2, "target": "red"}, …]},
  "entrypoint": null,
  "files": [],
  "raw_metadata": null
}
400 -> media is not an OME image
404 -> media is not found
```

`channels` (`OmeChannelInfo` with `OmeIntensityWindow`) and `pyramid_levels` (`OmePyramidLevel`) are strongly typed in
the OpenAPI schema. `raw_metadata` is omitted (`null`) and SQL-deferred by default to avoid shipping multi-megabyte
OME-XML on routine annotator opens; pass `include_raw_metadata=true` when verbatim container metadata is explicitly
needed.

### 5.3 Channel view

```http
GET /api/projects/{project_id}/dataset/media/{media_id}/channel-view
200 -> OmeChannelViewResponse: {"settings": [ … ], "is_default": true}

PUT /api/projects/{project_id}/dataset/media/{media_id}/channel-view
{"settings": [{"channel": 2, "color": "#3B6CFF", "enabled": true,
               "window_min": 120, "window_max": 4000}, …]}
200 -> OmeChannelViewResponse: {"settings": [ … ], "is_default": false}

DELETE /api/projects/{project_id}/dataset/media/{media_id}/channel-view
200 -> OmeChannelViewResponse: {"settings": [ … ], "is_default": true}
400 -> media is not an OME image
404 -> project or media is not found
422 -> channel index out of range or duplicated, invalid hex color, non-finite window, window_min >= window_max
```

`PUT` replaces the complete view; omitted channels are hidden. Multiple channels may use the same color.
An empty `settings` list hides every channel. Colors are normalized to uppercase `#RRGGBB`.
`DELETE` removes any saved display view row and returns the recomputed server defaults (`is_default: true`).
Updating or resetting this view never changes `channel_projection`, metadata, or the training thumbnail.

### 5.4 Rendering

```http
GET /api/projects/{project_id}/dataset/media/{media_id}/render?z=12&t=0&level=2&x=0&y=0&w=1024&h=1024&format=png&c=0|120:2400$3B6CFF,1|300:9800$27C46A,2|40:1500$E8503A
200 -> image/png (streamed incrementally) or image/jpeg (when format=jpeg), ETag: {settings_hash}
     -> `c` omitted:  Cache-Control: private, no-cache
     -> `c` present:  Cache-Control: private, max-age=31536000, immutable
304 -> If-None-Match matched
400 -> malformed `c` (bad index, min >= max, invalid hex color)
422 -> level, z, t, format, max_size, or region (x, y, w, h) invalid/out of range, render budget exceeded, or unreadable OME pixels
```

**Query parameters**

| Param              | Required            | Description                                                                                                                                                                                 |
| ------------------ | ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `z`, `t`           | no (default 0)      | Plane and time point.                                                                                                                                                                       |
| `level`            | no (default 0)      | Pyramid level; `0` = full resolution. `max_size` does **not** automatically switch pyramid levels.                                                                                          |
| `x`, `y`, `w`, `h` | no (all-or-nothing) | Level-local viewport crop (`x >= 0`, `y >= 0`, `w >= 1`, `h >= 1`); must all be supplied together and stay within the level bounds. Full-level regions canonicalize to the uncropped plane. |
| `c`                | no                  | Per-request channel view override (see syntax below).                                                                                                                                       |
| `max_size`         | no                  | Downsample the selected plane or region to fit this maximum side (1–16384 pixels), preserving aspect ratio; never upscales.                                                                 |
| `format`           | no (default `png`)  | Output encoding: streamed lossless `png` (fast zlib level 1, max 64 MiPx) or lossy `jpeg` (buffered) for interactive previews.                                                              |

**Channel view resolution (`c` parameter)**

- **`c` omitted:** uses the stored channel view (`PUT .../channel-view`), or server-computed 1st/99th percentile
  display defaults when no view is saved. This is display-only and separate from the immutable training projection.
- **`c` present:** applies the supplied view for this request only without persisting it (used for live slider
  preview or shareable view URLs).
- **Syntax:** `c=<index>|<min>:<max>$<RRGGBB>` entries, comma-separated (URL-encode the value):
  - Indices are **zero-based** (Geti syntax, not full OMERO.web query syntax).
  - Unlisted channels are hidden; an explicitly empty `c=` hides every channel and renders black.
  - Duplicate/out-of-range indices, non-finite windows, or invalid colors return `400`.
  - Channels composite additively and clamp to `0–255` (`value <= min → 0`, `value >= max → 255`, linear in between).
  - `gamma`, `inverted`, and `rgb` slot mode are deferred beyond v1 and can be added as extra `|`-separated fields.

**HTTP caching (`ETag` & `Cache-Control`)**

- `ETag` hashes the _effective_ render parameters (`media_id`, `z`, `t`, `level`, resolved `region`, resolved output
  size, `format`, enabled channels sorted by index, renderer version, and source file fingerprint) and is exposed to
  cross-origin browser clients.
- **`c` omitted:** `Cache-Control: private, no-cache` — browsers revalidate via `If-None-Match` so `PUT`/`DELETE
/channel-view` changes appear immediately; unchanged views return `304` with zero TIFF I/O.
- **`c` present:** `Cache-Control: private, max-age=31536000, immutable` — fully specified URLs can be cached
  indefinitely without revalidation.
- `If-None-Match` supports tag lists, weak tags, and `*`.

**Client rendering tips (non-normative)**

- During slider drags or panning, send `GET .../render?c=…&format=jpeg` with `max_size` or a viewport `x,y,w,h`
  region (throttled ~50–100 ms), optionally dropping one pyramid level while dragging, and fetch `format=png` on
  settle.
- Send `PUT .../channel-view` asynchronously on commit (pointer release or ~500 ms idle) with optimistic UI.
- If a render returns `422` for exceeding the 64 MiPx / 384 MiB render budget (§3.5.2), pick a coarser pyramid
  `level`, pass a viewport `x, y, w, h`, or reduce `max_size`.

**Deferred beyond v1:** optional `series` parameter for non-default OME series (validated against the container and
included in the ETag/cache key).

### 5.5 Plane listing, thumbnails, and raw downloads

```http
GET /api/projects/{project_id}/dataset/media/{media_id}/planes?z=&t=&limit=50&offset=0
200 -> OmePlanesWithPagination
{"items": [{"media_id": "...", "ome_image_id": "...", "z_index": 12, "t_index": 0,
            "annotation_data": {"media_id": "...", "annotations": [...], "user_reviewed": true,
                                "prediction_model_id": null, "subset": "unassigned"}}],
 "pagination": {"limit": 50, "offset": 0, "total": 1, "count": 1}}

GET /api/projects/{project_id}/dataset/media/{media_id}/thumbnail?z=12&t=0
200 -> image/jpeg, ETag: {settings_hash}, Cache-Control: private, no-cache
304 -> If-None-Match matched

GET /api/projects/{project_id}/dataset/media/{media_id}/binary?raw=true
200 -> image/tiff (single-file ome_image only; streams original file from disk)
400 -> raw=false, multi-file directory-backed OME image, or virtual ome_plane
404 -> media or source file not found
```

- **Plane listing (`/planes`):** lists annotated planes (including explicitly saved empty annotations), ordered by
  `t` then `z`. `z` and `t` independently filter the list; omitted coordinates include the whole axis. `limit`
  defaults to 50 (range 1–100); `offset` defaults to 0. Out-of-range coordinates return `400`. Planes whose
  annotations were deleted are omitted until saved again.
- **Plane thumbnails (`/thumbnail?z=&t=`):** requires both `z` and `t`, or can be addressed directly as
  `/{ome_plane_id}/thumbnail` after registration. Uses the lowest pyramid level, samples to ≤256 px, composites
  directly to RGB using the saved display view (or defaults), and crops/encodes as a 256×256 JPEG. Supports `ETag`
  - `304 Not Modified` and never registers planes or writes thumbnail files. Calling `/thumbnail` without `z`/`t`
    returns the immutable ingest-time container thumbnail.
- **Raw downloads (`/binary?raw=true`):** streams the unmodified single-file OME-TIFF directly (`FileResponse`,
  `image/tiff`), matching the Dataset Gallery's existing **Download** action (`getMediaDownloadUrl`). Requests with
  `raw=false`, multi-file directory-backed `.ome.zip` images, and virtual `ome_plane` records return `400` (use
  `/render` for browser pixel display).

### 5.6 Annotations, SAM embeddings, and statistics

No new annotation or SAM endpoints are required. Existing endpoints accept either the parent `ome_image` ID plus
`?z=&t=` or a registered `ome_plane` ID:

```http
GET    /api/projects/{project_id}/dataset/media/{media_id}/annotations?z=12&t=0
POST   /api/projects/{project_id}/dataset/media/{media_id}/annotations?z=12&t=0
DELETE /api/projects/{project_id}/dataset/media/{media_id}/annotations?z=12&t=0
400 -> missing/out-of-range z or t, coordinates on non-OME media, or mixing z/t with frame_index
404 -> media not found, or GET/DELETE on an unregistered plane

GET /api/projects/{project_id}/dataset/media/{media_id}/embeddings?z=12&t=0
200 -> application/octet-stream (MobileSAM safetensors; __metadata__ records level-0 size_x/size_y)
400 -> called on ome_image without z and t, or out-of-range coordinates
404 -> media not found
422 -> unreadable/invalid OME pixels
```

- **Lazy plane registration:** `_get_request_media` resolves an existing `ome_plane` or an unregistered-plane
  descriptor. Only `POST /annotations` registers the `ome_plane` and its dataset item (reusing the unique
  `(parent_id, z_index, t_index)` row on concurrent saves, without touching pixels). `GET`, `DELETE`, `/planes`,
  `/thumbnail`, and `/embeddings` never register planes. Deleting annotations keeps the plane row; deleting the
  parent `ome_image` cascades to its planes, dataset items, and label links.
- **SAM embeddings (`/embeddings`):** accepts `GET /{ome_image_id}/embeddings?z=&t=` (registered or unregistered
  planes) or `GET /{ome_plane_id}/embeddings` (registered planes). Renders a display-view-aware RGB input via
  `OmeRenderingService.render_rgb_for_plane()` using the coarsest pyramid level with longest side ≥ `SAM_INPUT_SIZE`
  (1024 px), clamped and aligned to the exact `SAM_INPUT_SIZE` aspect-preserving dimensions when larger than
  1024 px, while recording full level-0 `(size_x, size_y)` in safetensors `__metadata__` so browser prompt
  coordinates stay in level-0 annotation space.
- **Gallery & dataset statistics:** `LEAF_MEDIA_TYPES` includes video frames and OME planes (excluded from media
  list/count/IDs and dataset-view membership, included in dataset-item queries). Parent annotation-status, label,
  and subset filters aggregate across planes; an OME image is missing annotations while any of its `size_z * size_t`
  planes remains unannotated. `OmeImageView` exposes `size_z`, `size_c`, `size_t`, `is_multi_file`, and
  `annotation_status: {has_annotations, annotated_ome_planes}` directly in `GET /media` and `GET /media/{id}`.
  `GET /api/projects/{project_id}/dataset/statistics` (both full dataset and `?dataset_view_id=`) returns
  `ome_images` and `ome_planes` (`SUM(size_z * size_t)`) in `media_counts`, plus `annotated_ome_images` and
  `annotated_ome_planes` in `annotation_counts`.

### 5.7 Prediction

Generalize the range object additively; `range` keeps working for videos.

```python
class PlaneRange(BaseModel):
    z: IndexRange | None = None  # inclusive start/end/stride over Z
    t: IndexRange | None = None  # inclusive start/end/stride over T


class MediaPredictionRequest(BaseModel):
    media_id: UUID
    range: VideoRange | None = None       # videos (unchanged)
    plane_range: PlaneRange | None = None  # OME images (new)
```

`IndexRange` uses axis-neutral `start`, `end` and `stride` fields. `VideoRange` shares its validation
and range logic while preserving the existing `start_frame`, `end_frame` and `stride` video JSON fields.

An OME container requires `plane_range`; an omitted axis selects index zero, so `plane_range: {}`
selects `(z=0, t=0)`. When both axes are supplied, their Cartesian product is predicted in T-major,
Z-minor order. Bounds are checked against `SizeZ` and `SizeT`, including the declared inclusive
endpoints, before pixel reads. `range` and `plane_range` are mutually exclusive; `range` is video-only
and `plane_range` is OME-container-only. A registered `ome_plane` can be predicted directly by its ID
without a range.

Prediction reads full planes at **level zero** with the immutable ingest-time channel projection and
source intensity windows used for training (§3.6.1). It reuses `render_channel_projection()`, not the
mutable `/render` display view. RGB output is `(H, W, 3)` and grayscale is `(H, W, 1)`, both uint8.
The existing model preprocessing may resize that array to its configured input size; prediction
coordinates remain in the original level-zero plane coordinate system.

The response identifies each container-addressed prediction with the parent `id`, `z_index` and
`t_index`. A directly addressed registered plane retains its own `id` and also includes its coordinates.
Image/video responses omit the new coordinate fields, preserving their existing JSON shape.
Every selected OME plane is inferred independently: video keyframe skipping and nearest-keyframe
prediction copying do not apply across Z or T. Prediction neither registers planes/dataset items nor
creates temporary PNGs.

The existing `INFERENCE_MEDIA_LIMIT` (default 64) counts the requested Z/T Cartesian product alongside
images and video frames. `INFERENCE_OME_MAX_BYTES` (default 268435456, 256 MiB) additionally limits the
aggregate projected OME output bytes per request before decoding: `width × height × components`
per requested plane, with three components for RGB and one for grayscale.
A 4096×4096 RGB plane occupies 48 MiB, so at the default byte budget at most five such planes fit in
one request, and a single RGB plane larger than ~9200×9200 (~85 Mpx) exceeds the default 256 MiB ceiling.
Oversized requests fail explicitly with HTTP 400 before decoding; no pyramid level change or downsampling
is used to make them fit. Error messages report both exact byte counts and MiB values, distinguishing
multi-plane ranges that can be narrowed (with the exact max planes per request) from single full-resolution
planes that require raising `INFERENCE_OME_MAX_BYTES` (if RAM permits) or waiting for tiled/downscaled
inference.

Source reads and projection temporaries use the same bounded regions as training (at most 1048576
pixels and 256 rows per read). Unlike streaming PNG materialization, inference retains complete
projected arrays for its batch. The output byte limit is **not a total-process RAM limit**: decoder
buffers (subject to the separate TIFF segment limits), bounded projection temporaries, ordinary
image/video arrays, model preprocessing, model weights and predictions require additional memory.
Concurrent requests can multiply these costs. Raising the limit requires sufficient memory headroom.
Missing source payloads return HTTP 404; unreadable/invalid OME pixels return HTTP 400.

XY-region prediction, pyramid-level inference and overlap-aware tiled full-plane inference are
deferred. Full-plane level-zero prediction matches the training materialization and avoids introducing
crop offsets, pyramid coordinate transforms or duplicate merging in this step. However, model resizing
may erase small objects in large planes; tiling will require a separately specified sampling,
overlap and merging policy rather than silently changing the input semantics.

### 5.8 OpenAPI schemas and TypeScript generation

`OmeImageView` (`type: "ome_image"`) and `OmePlaneView` (`type: "ome_plane"`) are additive members of the `MediaView`
discriminated union. Field-level definitions live in the generated OpenAPI TypeScript types
(`application/ui/src/api/openapi-spec.d.ts`); regenerate after any backend schema change with:

```bash
# from application/backend/
just gen-api-spec --output-path ../ui/src/api/openapi-spec.json
# from application/ui/
npm run build:api
```

| Endpoint(s)                                    | OpenAPI / TS Schema Name(s)                                                   |
| ---------------------------------------------- | ----------------------------------------------------------------------------- |
| `POST /media`, `GET /media`, `GET /media/{id}` | `OmeImageView` (with `OmeImageAnnotationStatusView`), `OmePlaneView`          |
| `GET /media/{id}/ome`                          | `OmeImageMetadata`, `OmeChannelInfo`, `OmeIntensityWindow`, `OmePyramidLevel` |
| `GET\|PUT\|DELETE /media/{id}/channel-view`    | `OmeChannelViewResponse`, `OmeChannelSettings`, `OmeChannelSetting`           |
| `GET /media/{id}/planes`                       | `OmePlanesWithPagination`, `AnnotatedOmePlane`                                |
| `GET /dataset/statistics`                      | `DatasetStatisticsView` (`MediaCountsView`, `AnnotationCountsView`)           |
| `POST /media:predict`                          | `MediaPredictionRequest` (`PlaneRange`, `IndexRange`)                         |

Compact examples of the new/extended gallery and statistics payloads:

```json
// OmeImageView (in GET /media and GET /media/{id})
{
  "id": "7b073838-99d3-42ff-9018-4e901eb047fc",
  "name": "plate_A01",
  "type": "ome_image",
  "format": "ome_tiff",
  "width": 40000,
  "height": 30000,
  "size": 124518400,
  "size_z": 60,
  "size_c": 5,
  "size_t": 1,
  "is_multi_file": false,
  "source_id": null,
  "annotation_status": { "has_annotations": true, "annotated_ome_planes": 4 }
}
```

```json
// DatasetStatisticsView (in GET /dataset/statistics)
{
  "media_counts": {
    "images": 10,
    "videos": 3,
    "video_frames": 312,
    "ome_images": 2,
    "ome_planes": 24
  },
  "annotation_counts": {
    "annotated_images": 8,
    "annotated_videos": 2,
    "annotated_video_frames": 29,
    "annotated_ome_images": 1,
    "annotated_ome_planes": 5,
    "instances": 56,
    "instances_per_label": []
  }
}
```

---

## 6. Library impact

**None.** Because the backend materializes annotated planes as ordinary PNGs into the dataset revision, training,
quantization, evaluation and model export are unchanged, and exported models consume plain RGB outside Geti -
satisfying requirements 5 through 8.

The only reason to touch `libraries/getitune/` would be true N-channel training (feeding all `size_c` channels instead
of an RGB projection). That requires per-recipe input-conv changes and pretrained-weight adaptation, with real accuracy
questions. It is explicitly **out of scope** here and should be a separate proposal.

One item to verify: whether the library's preprocessing accepts 16-bit PNG, in case we later want to materialize at
native bit depth. If not, 8-bit after windowing is the answer, which is what this design does anyway.

---

## 7. Cloud scalability

What this design **enables without further schema or API change**:

- OME-Zarr: a new `OmeZarrReader` plus `container_format = "ome_zarr"`. The data model, all five new/changed tables,
  and every endpoint in §5 are reused verbatim.
- Remote stores: `MediaStorage` grows a URI + filesystem; `ome_images.files` already holds opaque strings. Training-set
  materialization becomes the pull-local boundary.
- Object-storage render cache: the cache key is a content hash, not a timestamp or a local path.
- Tile-based streaming: §5.4 already specifies the endpoint shape.

What is **deliberately deferred**:

- Actual remote/lazy reading. No requirement today; building it now means an `fsspec` dependency and a much larger test
  surface.
- Chunk-level caching and prefetching.
- Distributed rendering. Rendering is CPU-bound and cacheable; the existing background-task mechanism is sufficient
  until measured otherwise.

The cloud-scaling boundaries already in place are `MediaStorage`, the reader/handle protocol, object-shaped
upload requests, and pyramid metadata with `scale` and free-form `dimension_order`. Local companion archives use
the existing upload-ID request; future remote-source variants must be additive.

---

## 8. Implementation plan

Each step is independently mergeable and leaves feature integration branch green.

### Step 1 - Schema and migration

Rename `video_id` → `parent_id`, add `z_index`/`t_index`, widen both `size` columns, create `ome_images` and
`ome_channel_views`. Update `MediaRepository`, `dataset_view_repo` and all `video_id` references. No behaviour change.
This includes the two `VideoFrame.model_validate(db_media, from_attributes=True)` call sites in
`media_service.py::save_video_frame` / `get_video_frame_by_video_id_and_index`, and the `MediaDB(video_id=...)`
constructor call - all must be updated to map `parent_id` to the public `video_id` field explicitly (see §4.1).

_Testing._ Alembic upgrade/downgrade test on a DB seeded with projects, videos and video frames, asserting row counts
and FK integrity are preserved. Run the existing video integration suite unchanged - it is the regression gate for the
rename. Add a `testcontainers` integration test asserting a `size` value above 2^31 round-trips. **Add a contract
regression test** that uploads a video, creates a video frame, and asserts the `GET .../media/{id}` response still
serializes `video_id` (not `parent_id`) with the correct value - this is the gate for the "no breaking API changes"
decision driver and would not be caught by the existing suite if it only checks ORM-level behaviour.

### Step 2 - `MediaStorage` and reader/handle skeleton

Introduce `MediaStorage` and `MediaService.get_media_storage()`; make directory-backed media work for sizing, moving
and deletion. Define the `OmeReader` and `OmeImageHandle` protocols and reader registry, with no format
implementations.

_Testing._ Unit tests for `MediaStorage` over single-file and directory layouts: recursive size, move,
discard-on-failure, delete. Assert existing image/video media still resolve to the identical paths.

### Step 3 - `OmeTiffReader`

Implement `probe` / `open` and the handle's `read_region` using `tifffile`. Validate X/Y/C present, default Z/T to 1,
ignore unknown axes, and use series 0 in v1. Region reads must support full planes and crops at any available pyramid
level without exposing format-specific tile/chunk mechanics.

_Testing._ `tests/unit/services/ome/test_ome_tiff_reader.py` against small fixtures committed under `tests/assets/`:
XYC only, XYCZ, XYCZT, pyramidal, BigTIFF (a minimal one), and a non-OME TIFF that must be rejected cleanly.
Parametrize region selection over `(z, t)`, channels and pyramid levels; assert the `(C, H, W)` shape, dtype and a
known pixel value. Verify handle context-manager cleanup. Malformed OME-XML must raise `InvalidImageError`, not
propagate a `tifffile` exception.

### Step 4 - Ingest

`ImageFormat` gains `ome.tiff`/`ome.tif`; replace the `ImageFormat[ext.upper()]` lookup with a longest-suffix value
match in `_parse_media_format` **and** in `dataset_revision_service._parse_revision_item_from_df_row_dict`, which will
otherwise raise on compound suffixes. Add `MediaService.create_ome_image()`, extend the existing `:from-upload`
endpoint, and add the `/ome` endpoint. Support bounded `.ome.zip` companion-set extraction as well as single files.
Persist the fixed training channel projection at ingest; thumbnail from the lowest pyramid level at mid-Z/mid-T,
mirroring `create_video`. Introduce `MediaType.OME_IMAGE`, the `OmeImage` domain model and its API view here because
ingest responses and subsequent listing need them before step 6. Regenerate the API contract and UI types in this
step; the OME annotator UI remains a separate workstream.

_Testing._ Router unit tests for compound-extension parsing, including that `a.ome.tiff` resolves to `OME_TIFF` and
`b.tiff` still resolves to `TIFF`. Integration tests for upload of each fixture asserting the `MediaDB` + `OmeImageDB`
rows, the thumbnail file, and that a failed parse leaves no orphaned bytes on disk. Negative tests for limit violations
(413) and malformed metadata (422).

### Step 5 - Rendering and channel view

Default-settings computation, window/level compositing, the `/channel-view` endpoints, and in-memory `/render` with
ETag/browser caching instead of a server-side disk cache. Implemented with additive `max_size` downsampling through
the reader's existing `output_size` support;
omitting it preserves full selected-level dimensions. Annotation navigation and plane thumbnails remain step 6.

_Testing._ Unit tests for the window/level transform (boundary values at `min`, `max`, midpoint; clipping; a disabled
channel contributing zero). Golden-image test for a known fixture + known settings. Revalidation tests: identical
effective settings produce the same ETag; `PUT /channel-view` changes the ETag; matching requests return 304 without
rendering. Concurrent renders return identical complete PNG bytes, and rendering/default computation write no files.
Validation tests for the 422 cases in §5.3.

### Step 6 - Annotation

`MediaType.OME_IMAGE` / `OME_PLANE`, Pydantic `OmeImage` / `OmePlane`, idempotent lazy `create_ome_plane`,
`z`/`t` in `_get_request_media`, paginated `/planes` with per-plane annotations, and bounded in-memory plane
`/thumbnail`. Shared `LEAF_MEDIA_TYPES` covers media and dataset-view listing/membership filters plus demo-file
selection; genuinely video-specific statistics remain video-only. Parent annotation status and label/subset filters
also include OME planes. Neither reads nor thumbnails register a plane; the first annotation save registers both
the plane and its dataset item, without materializing pixels. Coordinate uniqueness is included in the original OME
migration; video frame indexing is unchanged.

`get_dm_dataset()` requires an explicit materialization workspace when converting annotated OME planes for
training (step 7). Other conversions reject selected virtual planes before resolving nonexistent binary paths.
This includes direct export of the live dataset, with or without unannotated items. Export a saved training
revision to use its materialized PNGs, or select a view without OME planes. Planes are never silently skipped
because their pixels are virtual; existing task-specific annotation filtering still applies.

_Testing._ Integration test: annotate `(z=12, t=0)`, assert exactly one `ome_plane` row plus one `dataset_item`;
re-annotate and assert no duplicate row (this is what `uq_parent_id_z_index_t_index` guards). Out-of-range `z`/`t`
returns 400. Media listing and counting must exclude `ome_plane` rows exactly as they exclude `video_frame`. Deleting
the parent returns 204 - cascades to planes, items and labels.

### Step 7 - Training

Annotated planes selected for a new training revision are rendered as level-zero PNGs using the fixed channel
projection computed at ingest time (§3.6.1). RGB output has three channels, with unassigned targets black;
grayscale output is a single-channel PNG. Rendering uses immutable source intensity ranges, not the current
display channel view, and never downsamples or rescales annotation coordinates.

`OmeTrainingMaterializer` reads bounded regions and streams PNG scanlines to a private per-run temporary workspace.
Reads cover at most 1048576 pixels and 256 rows; output strips normally contain at most 1048576 pixels
(3 MiB for RGB). A 4096×4096 plane therefore needs 16 full-width reads instead of 64.
The strip budget balances TIFF decode reuse against projection temporaries; it is not a total-process RAM limit.
A single scanline may occupy up to 8 MiB; wider planes fail explicitly rather than silently changing resolution.
Dataset conversion stages expected PNG paths without decoding OME pixels, applies the usual annotation,
subset, task and dataset-view filtering, and then materializes only retained sample IDs. Empty-labeled training
planes discarded by the task's sample factory therefore require no decoding or temporary PNGs and cannot fail
the revision because their pixels are unreadable or exceed rendering limits. Revision export copies
the selected samples into `dataset_revisions/<id>/images/` and saves the parquet rows plus
`ome_channel_projections.json`. The sidecar records only parents represented in the converted dataset and retains
each parent's actual stored projection, including mixed RGB/grayscale policies. Its size is included in revision
size accounting; no revision database schema change is needed.

Training reloads the saved revision before removing temporary files, so initial training, subsequent revision
reuse, quantization and revision export all consume persistent images. Changes to the display view or removal of
the original OME payload cannot change those saved pixels. Failed materialization removes its incomplete PNG;
failed revision export, sidecar copy or database insertion removes the partial revision directory and propagates
the error.

_Testing._ Integration tests build revisions with three annotated planes and an unannotated plane, assert the
PNG pixels, parquet rows, dimensions, unchanged bounding boxes, subset counts and projection sidecar, and reload
after deleting the temporary PNGs and source payload. The saved samples also pass through the real training
dataset loader and COCO export. Additional cases cover view scoping, mixed parent projection policies and
failure cleanup. Unit tests verify bounded level-zero reads, RGB/grayscale PNG decoding and resource
cleanup. Existing projection-strategy tests cover 3-channel identity, wavelength selection, >3-channel fallback
and <3-channel padding. `tests/bdd/features/ome_training.feature` defines the `@ome`
upload → annotate → train → quantize → export gate using a generated fixture and a one-epoch ResNet-18 run.
Its step bindings are dry-run validated; full execution remains pending and is not established by the
revision-level tests.

### Step 8 - Prediction

`PlaneRange`, `MediaService.get_plane_binaries()`, and `MediaNumpyLoader` support full-plane level-zero
prediction with the immutable training projection (§5.7). Plane ranges expand over Z/T with explicit
count and projected-output byte limits. Inference result keys distinguish `(media_id, z_index, t_index)`
from the existing `(media_id, frame_index)` image/video keys; no video keyframe interpolation is applied
to OME planes. Direct registered-plane prediction is supported without a materialized PNG.

_Testing._ Compare inference pixels with decoded training PNGs for RGB/grayscale projections and fixed
intensity windows after changing the display view. Predict over a `PlaneRange` with strides, assert distinct
coordinates and predictions, and verify no new files or database rows. Cover invalid ranges, missing/unreadable
payloads and exact byte-budget boundaries. Existing image/video prediction tests gate their unchanged result
keys, keyframe behavior and response JSON. XY regions, tiling and pyramid inference remain out of scope.

### Step 9 - OME-Zarr

`OmeZarrReader` and `OmeZarrImageHandle` (`app/services/ome/ome_zarr_reader.py`) add local OME-Zarr support for both
OME-NGFF v0.4 (Zarr v2: `.zattrs` / `.zgroup` / `.zarray`) and OME-Zarr v0.5 (Zarr v3: `zarr.json` with
`attributes.ome`, including sharded arrays) via `zarr~=3.1`, with no database schema migration and no breaking API
changes. `OmeReaderRegistry` registers `OmeZarrReader` alongside `OmeTiffReader` and propagates `max_segment_bytes`
to enforce the inner-chunk decode limit.

`ImageFormat.OME_ZARR` (`"ome.zarr"`) and `.zarr.zip` / `.ome.zarr.zip` uploads reuse `extract_ome_archive` (locating
the shallowest `zarr.json` / `.zattrs` entrypoint), `MediaService.create_ome_image` (verifying `container_format ==
"ome_zarr"`), `OmeRenderingService` (including a metadata-only stat fast path in `_context` for large Zarr chunk
trees), plane annotation, training materialization (`ome_channel_projections.json` with `container_format: "ome_zarr"`),
and full-plane prediction. Remote stores (`remote` upload source kind) and HCS plates remain deferred.

_Testing._ Unit tests in `tests/unit/services/ome/test_ome_zarr_reader.py` cover NGFF v0.4 and v0.5 (including
sharding), axes layouts (`YX`, `CYX`, `ZCYX`, `TZCYX`, `CTZYX`), multi-level and 3D Z-pyramids, `omero` metadata and
missing-`omero` defaults, `read_region` crops/channels/duplicates/`output_size`/`output_region`, `chunk_height`,
`max_segment_bytes`, path/symlink escape rejection, and non-OME / HCS plate rejection. Integration tests in
`tests/integration/services/test_ome_zarr.py` exercise `.zarr.zip` ingest, format-mismatch rejection, channel view and
rendering, plane annotation, training revision materialization, prediction loading, and deletion cleanup.

---

## 9. Risks

| Risk                                                                       | Mitigation                                                                                                                                                                                                                                                            |
| -------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| New `tifffile` dependency                                                  | Verify licence and that it reaches `geti.spec` `hiddenimports`; PyInstaller smoke test in step 3.                                                                                                                                                                     |
| `video_id` → `parent_id` rename churn                                      | Mechanical; step 1 is isolated and gated by the existing video suite. If rejected, keep the name and document it as "parent media" - the rest of the design is unaffected.                                                                                            |
| `video_id` rename breaks public `VideoFrame`/`VideoFrameView` construction | `from_attributes=True` auto-mapping silently fails once the ORM attribute is `parent_id`; fix by mapping explicitly in `media_service.py` (see §4.1) and gate with the contract test added in step 1.                                                                 |
| Render latency makes Z/T scrubbing unusable                                | Measure at step 5 on a pyramidal BigTIFF fixture. If partial rendering is needed, extend `/render` with region parameters.                                                                                                                                            |
| Large stores blow past disk limits                                         | Enforce limits in `create_ome_image` through the settings layer, never ad hoc; cover with the 413 test in step 4.                                                                                                                                                     |
| RGB projection loses information needed for accuracy                       | Accepted for v1. The projection is a fixed, deterministic mapping (§3.6.1), decoupled from the mutable `OmeChannelView`, and recorded per-image and per-revision so it can be compared fairly against future N-channel training.                                      |
| Full-plane inference exceeds available memory                              | Bound aggregate projected OME output bytes with `INFERENCE_OME_MAX_BYTES` and requested plane count with `INFERENCE_MEDIA_LIMIT`; decode/project bounded regions. These limits exclude model/decoder memory and are per request, so reserve headroom for concurrency. |
| Small objects disappear when a large plane is resized for inference        | Keep level-zero input consistent with training; do not silently switch pyramid levels. XY crops and overlap-aware tiled inference need a separate coordinate/sampling/merging design.                                                                                 |
| Downgrade path with OME media present                                      | Downgrade refuses to run if any `ome_image` row exists; documented in [`migration-guidelines.md`](migration-guidelines.md).                                                                                                                                           |

---

## 10. Out of scope

- N-channel (C > 3) model input in `getitune`.
- Remote/lazy store reading, chunk-level caching, and OME-Zarr HCS plates.
- Selecting a non-default OME series in v1; series 0 is used.
- Companion sets whose only OME-XML entrypoint is an external XML file rather than an OME-TIFF.
- Non-XYCZT axes.
- UI implementation (separate workstream; this document fixes the contract it consumes).
- Full-fidelity dataset export/import of OME media — export/import carries materialized PNGs and annotations only.
- XY-region prediction, pyramid-level inference and overlap-aware tiled full-plane inference.
