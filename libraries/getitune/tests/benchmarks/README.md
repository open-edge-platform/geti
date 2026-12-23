# Instance Segmentation Preprocessing Benchmarks

Benchmarks comparing the **polygon-native** instance segmentation data pipeline against the legacy **dense-mask** pipeline across CPU DataLoader preprocessing, Kornia GPU batch augmentation, and model-boundary target materialization.

All tests are marked `@pytest.mark.benchmark`, so they are excluded from the default `just test-unit` sweep and run only when invoked explicitly.

## Rationale

Dense instance masks scale as `O(N × H × W)` bytes per image, whereas polygons scale as `O(N × V × 2)` floats. That cost shows up across six boundaries of the training and evaluation pipeline, which these benchmarks isolate instead of mixing into a single number:

1. **CPU DataLoader baseline (`test_synthetic_sweep`)** — Measures decode, `Resize` to `1024×1024`, `RandomHorizontalFlip`, and multi-worker IPC (`num_workers=2`) across the diagonal sweep (`512×512 / n=1 / v=4`, `1024×1024 / n=10 / v=20`, `2048×2048 / n=50 / v=100`). Mirrors Mask R-CNN, Mask2Former, and EoMT recipes.
2. **Heavy CPU augmentation profiles (`test_augmentation_profiles`)** — Runs two recipe-faithful pipelines on a representative cell (`1024×1024 / n=10 / v=20`) to measure transforms where dense-mask allocation and compositing dominate:
   - `crop_zoom`: `RandomZoomOut → RandomIoUCrop → SanitizeBoundingBoxes → Resize` (RF-DETR Seg recipes).
   - `mosaic`: `CachedMosaic → FilterBoundingBoxes → RandomHorizontalFlip` with `transforms.prepare(dataset)` (YOLO11 / YOLO26 / RTMDet Seg recipes).
3. **Kornia batch augmentation (`test_gpu_augmentation_pipeline` & `test_gpu_augmentation_real_dataset`)** — Times `GPUAugmentationPipeline([RandomHorizontalFlip(p=1.0), Normalize(...)])` directly on batches without DataLoader I/O noise. Isolates Kornia's dense-mask warping (`float32` conversion in chunks), pinned H2D transfer on CUDA, and peak VRAM against packed polygon coordinate transforms. Automatically runs on CUDA or XPU when available, falling back to CPU.
   - `test_gpu_augmentation_pipeline` runs on the synthetic `DIAGONAL_SWEEP` (`batch_size=2`).
   - `test_gpu_augmentation_real_dataset` runs H2D + Kornia on real batches selected via `--dataset` / `--data-root` (`batch_size=4`, skipped when neither is provided).
4. **Model-boundary materialization (`test_model_boundary_rasterization`)** — Compares median per-image latency, dense tensor memory, and peak VRAM across the three downstream polygon consumers (always runs on CPU for `_rasterize_coco`, and automatically adds CUDA/XPU for `_rasterize_torch` when available):
   - `full_canvas_rasterize`: dense `(N, H, W)` masks (RTMDet / RF-DETR / EdgeCrafter training).
   - `roi_rasterize_crop`: RoI-only `(N, 28, 28)` targets (Mask R-CNN / TVMaskRCNN training).
   - `direct_rle_from_polygons`: direct COCO RLE encoding without allocating dense masks (validation/test metrics, Ultralytics, OpenVINO, Hugging Face).
5. **High-resolution tiling (`test_tiling_throughput`)** — Compares polygon vs dense-mask DataLoader throughput and worker RSS through `TileDatasetFactory` on `2048×2048 / n=200` images tiled into `400×400` crops (`overlap=0.2`) and resized to `512×512`.
6. **Ultralytics proto-resolution collate (`test_ultralytics_collate`)** — Compares `instance_seg_collate_fn` on normalized polygon `segments` (rasterized once at `imgsz // 4`) vs full-resolution dense `masks`.
7. **Real-dataset 3-arm control (`test_control_experiment`)** — Compares `DETECTION` (speed ceiling), `INSTANCE_SEGMENTATION (mask)`, and `INSTANCE_SEGMENTATION (polygon)` on a real dataset selected via `--dataset` / `--data-root`. Skipped automatically when neither is provided.

## Metrics & Artifacts

- **DataLoader tests** (`test_synthetic_sweep`, `test_augmentation_profiles`, `test_control_experiment`):
  - `samples_per_s` & `polygon_speedup_over_mask` — end-to-end wall-clock throughput after warmup.
  - `peak_worker_rss_mb` & `worker_rss_reduction_x` — peak RSS summed across DataLoader worker processes (sampled at 50 Hz via `PeakRSSSampler`). Because each arm spawns fresh workers, worker RSS is isolated per arm.
- **Batch & boundary microbenchmarks** (`test_gpu_augmentation_pipeline`, `test_gpu_augmentation_real_dataset`, `test_model_boundary_rasterization`):
  - Median per-batch / per-image latency (`*_ms`, plus `*_h2d_plus_aug_ms` for host-to-device transfer + Kornia on GPU) after warmup, synchronized on CUDA/XPU/MPS.
  - Annotation tensor footprint (`*_mb`), peak accelerator memory (`*_peak_vram_mb` on CUDA/XPU), and speedup ratios.

Every test writes a JSON report to `<output-root>/preprocessing/` (default `.benchmarks/preprocessing/`).

## How to Run

Run all commands from `libraries/getitune/`. Pass `--log-cli-level=INFO` to print the one-line summary for each test live in the terminal.

### Full synthetic + boundary suite (~2–3 min)

```bash
just bench-preprocessing --log-cli-level=INFO --output-root /tmp/getitune-bench
```

### Targeted subsets

```bash
# Heavy CPU augmentation profiles only (RF-DETR crop/zoom & YOLO/RTMDet mosaic)
just bench-preprocessing -k test_augmentation_profiles --log-cli-level=INFO

# Kornia GPUAugmentationPipeline comparison only (~3s on CPU)
just bench-preprocessing -k test_gpu_augmentation_pipeline --log-cli-level=INFO

# Model-boundary rasterize vs RoI crop vs direct RLE only (~2s on CPU; also runs CUDA/XPU when available)
just bench-preprocessing -k test_model_boundary_rasterization --log-cli-level=INFO

# High-resolution tiling (polygon clipping vs dense-mask slicing)
just bench-preprocessing -k test_tiling_throughput --log-cli-level=INFO

# Ultralytics collate (proto-resolution polygon rasterization vs full-res dense masks)
just bench-preprocessing -k test_ultralytics_collate --log-cli-level=INFO

# Single sweep cell (e.g., high-res 2048x2048 with 50 instances)
just bench-preprocessing -k s2048_n50_v100 --log-cli-level=INFO
```

### Real-dataset benchmarks (Kornia GPU aug & 3-arm control)

Select any instance-segmentation dataset accepted by `getidata.export_import.import_dataset` (COCO, YOLO, Datumaro, etc.) via `--data-root` and/or `--dataset`:

- `--data-root /path/to/datasets --dataset <name>` (dataset lives at `/path/to/datasets/<name>`)
- `--data-root /path/to/dataset` or `--dataset /path/to/dataset` (direct dataset directory)
- `--max-batches N` (optional; defaults to `50` with a fixed-seed deterministic shuffle capped at one epoch, pass `--max-batches 0` for a full epoch)

```bash
# Kornia GPUAugmentationPipeline (50 shuffled batches, H2D + aug latency + peak VRAM on CUDA/XPU)
just bench-preprocessing -k test_gpu_augmentation_real_dataset \
  --data-root /path/to/datasets \
  --dataset satellite_building \
  --output-root /tmp/getitune-bench \
  --log-cli-level=INFO

# Full-epoch Kornia run (exact worst-case VRAM across the entire training split)
just bench-preprocessing -k test_gpu_augmentation_real_dataset \
  --data-root /path/to/datasets \
  --dataset wgisd \
  --max-batches 0 \
  --log-cli-level=INFO

# 3-arm CPU DataLoader control (detection vs dense-mask vs polygon)
just bench-preprocessing -k test_control_experiment \
  --data-root /path/to/datasets \
  --dataset wgisd \
  --output-root /tmp/getitune-bench \
  --log-cli-level=INFO
```

#### Recommended datasets (from `benchmark_manifest.yaml`)

The mask-vs-polygon gap scales primarily with **instances per image (`N`)** and image resolution:

| Dataset                          | Suitability                      | Why                                                                                                                                                                                  |
| -------------------------------- | -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `satellite_building`             | **Best stress test**             | Highest instance density (dozens of building footprints per aerial tile), native polygons, public Hugging Face download — best for exposing peak VRAM spikes and worker RSS savings. |
| `wgisd`                          | **Best fast / lightweight pick** | High-res images with many overlapping grape clusters (10–30+ instances/image), native COCO polygons, only 137 images (`weekly`, public GitHub download).                             |
| `pcb_defect`, `pothole`, `cardd` | Moderate                         | Moderate instance counts (~2–8/image); `cardd` requires Kaggle credentials.                                                                                                          |
| `oxford_pets`, `brain_tumor`     | **Not recommended**              | Mostly 1 instance per image — image decode/flip/normalize dominates and dense-mask overhead is minimal.                                                                              |

### Comparing branches / PR impact

Run against two checkouts into separate `--output-root` directories and render a Markdown summary (with optional baseline diff):

```bash
just bench-preprocessing --output-root /tmp/bench-after --log-cli-level=INFO
python -m tests.benchmarks.report /tmp/bench-after
python -m tests.benchmarks.report /tmp/bench-after --baseline /tmp/bench-before
```

## Layout

| File                               | Purpose                                                                                                                                                            |
| ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `test_preprocessing_throughput.py` | Pytest benchmark entry points and assertions                                                                                                                       |
| `harness.py`                       | CPU profiles, `run_once` (with tiling), `benchmark_gpu_augmentation`, `benchmark_model_boundary`, `benchmark_ultralytics_collate`, `control_experiment`            |
| `report.py`                        | CLI to render JSON benchmark artifacts as Markdown tables and diff against a baseline run                                                                          |
| `synthetic.py`                     | Deterministic synthetic COCO generator and `DIAGONAL_SWEEP` cells                                                                                                  |
| `rss.py`                           | `PeakRSSSampler` for isolated worker RSS tracking                                                                                                                  |
| `conftest.py`                      | `--dataset`, `--max-batches`, `benchmark_dataset`, `benchmark_max_batches`, and `benchmark_report_dir` fixtures (`--data-root` / `--output-root` in root `tests/`) |
