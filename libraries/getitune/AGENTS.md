# Geti Library Agent Guide

Component guide for `libraries/getitune/` — the `getitune` Python package (the Geti training
library). Read this together with the repo-wide `../../AGENTS.md` and the matching
skill `.agents/skills/geti-library-dev/`.

## What This Component Is

- `getitune` is a low-code transfer-learning computer-vision library.
- It is published to PyPI and consumed by `application/backend/` as an editable
  `uv` source with the `getitune[cpu|xpu|cuda]` extras.
- Python 3.11+, PyTorch, PyTorch Lightning, OpenVINO, Datumaro.

## Package Layout (`src/getitune/`)

| Directory    | Responsibility                                                                                                                                                        |
| ------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `backend/`   | Multi-backend implementations: `lightning/` (training), `openvino/` (inference), `huggingface/`, `ultralytics/`.                                                          |
| `models/`    | Central re-export hub that exposes model classes from every backend under one namespace.                                                                              |
| `recipe/`    | YAML recipe configs organized by task (`classification/`, `detection/`, `instance_segmentation/`, `keypoint_detection/`, `semantic_segmentation/`, shared `_base_/`). |
| `engine/`    | Abstract `Engine` base class defining the `train` / `test` / `predict` / `export` interface.                                                                          |
| `cli/`       | Command-line entry points (jsonargparse) for `train`, `test`, `predict`, `export`, `benchmark`, `find`.                                                               |
| `data/`      | Lightning `DataModule`, dataset factories, augmentation pipelines, samplers.                                                                                          |
| `config/`    | Typed dataclasses for configuration (`device.py`, data, explain, …) plus YAML helpers.                                                                                |
| `types/`     | Enums and type aliases (`TaskType`, `DeviceType`, `ExportFormat`, `Precision`, …).                                                                                    |
| `tools/`     | `AutoConfigurator` (model → recipe mapping). Exporters live under each backend (`backend/<name>/exporter/`).                                                          |
| `metrics/`   | Metric callables and evaluation logic.                                                                                                                                |
| `utils/`     | Shared utilities: recipe discovery (`recipes.py`), device helpers (`device.py`).                                                                                      |
| `benchmark/` | Benchmark manifest parsing and regression runner.                                                                                                                     |

## Multi-Backend Design

- Compute/framework backends live under `src/getitune/backend/`:
  - `lightning/` — the primary **training** backend (PyTorch Lightning). Holds
    production models (YOLOX, RT-DETR, MaskRCNN, SegNext, EfficientNet,
    MobileNetV3, ViT, …) plus optimizers, schedulers, callbacks, exporters, and
    XPU accelerator/strategy support under `lightning/accelerators/`.
  - `openvino/` — an **inference-only** backend (`OVEngine`, `OVModel`,
    `OVDetectionModel`, …) for deploying exported IR/ONNX models.
  - `huggingface/` — training backend built on Hugging Face Transformers
    (`GetiTuneHFTrainer`, `HFDetectionModel`, `HFInstSegModel`, …).
  - `ultralytics/` — wraps Ultralytics YOLO models. It is an optional pip extra
    (`getitune[ultralytics]`, imported behind `try/except`), but `just venv` always installs it
    and its tests are required, so treat it as a full backend.
- `src/getitune/models/__init__.py` re-exports classes from each backend so
  callers use one import path (`from getitune.models import YOLOX, OVDetectionModel`).
- There is **no explicit model registry**. Models are resolved by fully-qualified
  `class_path` inside recipe YAML and instantiated by jsonargparse.

### Device / accelerator abstraction

- `TaskType` and `DeviceType` enums live in `src/getitune/types/`. Supported
  device types include `auto`, `cpu`, `gpu`, `xpu`, `mps`, and others.
- `DeviceConfig` (`src/getitune/config/device.py`) carries the accelerator and
  device count into the Lightning trainer.
- Device capability checks (e.g. `is_xpu_available()`) live in
  `src/getitune/utils/device.py`.
- **Guard device-specific code with capability checks, never import-time
  failures.** XPU is first-class; do not add hard CUDA-only imports.

## Task Types

Defined in `src/getitune/types/task.py`:

- Classification: `MULTI_CLASS_CLS`, `MULTI_LABEL_CLS`
- Detection: `DETECTION`, `KEYPOINT_DETECTION`
- Segmentation: `INSTANCE_SEGMENTATION`, `SEMANTIC_SEGMENTATION`

Both model implementations (`backend/lightning/models/<task>/`) and recipes
(`recipe/<task>/`) are organized by these task types.

## Recipes

- A recipe is a Lightning-CLI YAML file at
  `src/getitune/recipe/<task>/<model_name>.yaml`.
- Typical sections:
  - `task` — a `TaskType` value.
  - `model` — `class_path` + `init_args` (model name, `label_info`, optimizer,
    scheduler, …).
  - `engine` — device/accelerator.
  - `data` — path to a shared base data config under `recipe/_base_/data/`.
  - `callbacks` and `callback_monitor` — training callbacks and the monitored metric.
  - `overrides` — training hyperparameters (`max_epochs`, `batch_size`, input size).
- Recipes are **self-discovering**: `src/getitune/utils/recipes.py` (`list_models`)
  globs `recipe/**/*.yaml`. Placing a file in the correct task folder is enough —
  there is no registry to update.
- `LightningEngine.from_config()` parses a recipe and instantiates the model,
  datamodule, and callbacks.

## Adding a New Model

1. **Implement the model class** under
   `src/getitune/backend/lightning/models/<task>/`, inheriting the task base
   class (e.g. `LightningDetectionModel`, `LightningMulticlassClsModel`), which
   all derive from `LightningModel` (`backend/lightning/models/base.py`).
   Implement `_create_model(...)` and `forward_for_tracing(...)` (used for export).
2. **Export the class** from the task package `__init__.py` (and optionally the
   root `models/__init__.py`).
3. **Add a recipe** at `recipe/<task>/<model_name>.yaml` pointing `model.class_path`
   at the new class.
4. **No registration is required** — the model appears in
   `list_models(task=...)` and is trainable immediately.
5. Add or update unit tests (`tests/unit/`, mirroring the source tree) and, when
   relevant, Lightning backend tests (`just test-unit-lightning`).

## Model Manifests

- Inside `libraries/getitune/` the model config **is the recipe** — there is no per-model
  manifest file in this package.
- **Per-model manifests live in the backend, not the library**, but the two are
  tightly connected. `application/backend/app/supported_models/manifests/<task>/<model>.yaml`
  holds the Geti-facing model manifest (`id`, `name`, `pretrained_weights`,
  `stats`, and a Geti-style `hyperparameters`/augmentation block). These are
  loaded by `app/services/model_manifest_service.py` into the
  `app/models/model_manifest.py::ModelManifest` model and surfaced through the
  `model_architectures` API. Recommended architectures per task are declared in
  `app/supported_models/model_recommendations.py`.
- The bridge from a backend manifest to a library recipe is
  **`GetiConfigConverter`** (`application/backend/app/execution/common/geti_config_converter.py`).
  `GetiConfigConverter.convert(config)` takes the Geti manifest/config dict and
  produces a `getitune` recipe dictionary: it resolves the manifest `id` to a
  library recipe path via `RecipeResolver.TEMPLATE_ID_MAPPING`
  (`application/backend/app/execution/common/recipe_resolver.py`, relative to
  `get_getitune_root_path() / "recipe"`), then maps
  Geti hyperparameter and augmentation names onto the getitune/kornia/torchvision
  class paths and args (see `HyperparametersUpdater` and `TransformsUpdater` in
  the same module). So when you rename or restructure a recipe or its
  hyperparameters here, keep the backend manifest and `GetiConfigConverter`
  mapping in sync or backend training breaks.
- A **benchmark manifest** (`libraries/getitune/benchmark_manifest.yaml`,
  `libraries/getitune/benchmark_catalog.yaml`) drives regression/benchmark runs. It is
  parsed by `src/getitune/benchmark/manifest.py` into dataclasses
  (`BenchmarkManifest`, `TaskSection`, `ModelEntry`, `Scenario`, `CriteriaConfig`)
  and maps model names to recipe paths, datasets, scenarios, and accuracy criteria.
  This manifest is for CI/testing only.

## Engine & CLI

- `Engine` (`src/getitune/engine/engine.py`) is the abstract base with
  `train`, `test`, `predict`, `export`, `is_supported`, and the `from_config`
  factory.
- `LightningEngine` (`backend/lightning/engine.py`) is the main training engine;
  `OVEngine` (`backend/openvino/engine.py`) is inference-only.
- CLI (`src/getitune/cli/cli.py`) exposes `train`, `test`, `predict`, `export`,
  `benchmark`, and `find`, e.g.
  `getitune train --config recipe/detection/yolox_s.yaml --data_root <path>`.

## Tiling

Tiling splits a large image into overlapping tiles for training and inference of detection and
instance segmentation (semantic segmentation has a tile path too). It is supported by the
**Lightning** backend. OpenVINO inference can evaluate tiled detection and instance segmentation
models (`OVSegmentationModel` has no tiled path). The Hugging Face and Ultralytics backends do not
support it: their models have no `tile_config` and no `forward_tiles`, and the Ultralytics
configurator defaults tiling off (`enable_tiler=False`).

Flow, in order:

1. **Config**: `TileConfig` (`config/data.py`). `adapt_tile_config` (`data/utils/`, called from
   `data/module.py`) picks tile size and overlap from the training data when adaptive tiling is on.
2. **Training tiles**: a dataset transform on the train subset cuts tiles with the tilers in
   `libraries/getidata/src/getidata/tiling/tilers.py`. Keep 20 MP images cheap: avoid
   full-image dense copies (especially masks) and extra decodes.
3. **Val/test tiles**: `TileDetTestDataset`, `TileInstSegTestDataset` and `TileSemanticSegTestDataset`
   (`data/dataset/tile.py`) yield the tile entities of one image. Their `collate_fn` groups them into
   a `TileBatchData` subclass (`data/entity/tile.py`), so one batch holds all tiles of one image.
   Ground truth stays in the original image space; do not rescale it with the tiles.
4. **Inference and merge**: the Lightning model's `forward_tiles` (`backend/lightning/models/*/base.py`)
   runs the tiles in chunks and merges them with `DetectionTileMerge`, `InstanceSegTileMerge` or
   `SegmentationTileMerge` (`backend/lightning/tools/tile_merge.py`). Detection and semantic
   segmentation collect the chunk results and call `merge`; instance segmentation merges
   incrementally (`add` per chunk, then `finalize`). To bound memory at 20 MP, instance masks are
   kept as tight per-tile crop RLEs (`_instance_crops`) until NMS has dropped duplicates; only the
   survivors are pasted into full-image masks, as dense `Mask` or as `RLEMasks` when that would
   exceed `MAX_DENSE_MASK_BYTES`. `as_rle` (`data/utils/structures/mask/mask_util.py`) only
   serializes an existing mask structure for metrics. `OVDetectionModel` and
   `OVInstanceSegmentationModel` have their own `forward_tiles` for evaluating exported models.
5. **Export**: `TaskLevelExportParameters.tile_config` (`types/export.py`) writes `tile_size`,
   `tiles_overlap` and `max_pred_number` into the exported `model_info`. Model API's tiler reads
   them and tiles at inference time. A model class takes part only if it has a `tile_config`
   init parameter (`can_pass_tile_config` in `utils/utils.py`).

Adding tiling to a Lightning model (OpenVINO models get their `tile_config` from the datamodule
and use the Model API tilers, so they take no constructor argument):

- Accept `tile_config: TileConfig = TileConfig(enable_tiler=False)` and pass it to the base class;
  the task base class provides `forward_tiles` and the export metadata.
- Add `recipe/<task>/<model>_tile.yaml`. Detection and semantic segmentation recipes point `data` at
  `recipe/_base_/data/detection_tile.yaml` or `semantic_segmentation_tile.yaml`. Instance
  segmentation recipes keep `data: ../_base_/data/instance_segmentation.yaml` and enable tiling
  through `overrides.data.tile_config`. Tiling does not work with mosaic or mixup scheduling, so
  leave out `AugmentationSchedulerCallback`.
- Geti application (detection and instance segmentation only, the tasks with supported-model
  manifests that expose tiling): set `capabilities.tiling` in
  `application/backend/app/supported_models/manifests/<task>/<model>.yaml`. The task `base.yaml`
  defaults it to `true` and a model overrides it with `false`. When it is `false`,
  `training_configuration_service.py` strips the tiling parameters from the training configuration.
- Test with images much larger than the tile size (the assets in `tests/assets/` are small), and
  check memory as well as accuracy. Tiled results must be close to a non-tiled run.
- The instance segmentation mask-crop path depends on the pinned `openvino-model-api` version.

## Commands

Work from `libraries/getitune/`. See `.github/instructions/getitune.instructions.md` for the
full table.

| Task                      | Recipe                                 |
| ------------------------- | -------------------------------------- |
| Create venv               | `just venv --device cpu\|xpu\|cuda`    |
| Refresh lockfile          | `just venv-lock`                       |
| Lint + type-check         | `just lint`                            |
| Ruff only                 | `just ruff`                            |
| Pyrefly only              | `just pyrefly`                         |
| Auto-fix lint             | `just ruff-fix`                        |
| Unit tests                | `just test-unit -- <pytest args>`      |
| Lightning backend tests   | `just test-unit-lightning -- <args>`   |
| Ultralytics backend tests | `just test-unit-ultralytics -- <args>` |
| HF backend tests          | `just test-unit-huggingface -- <args>` |
| OpenVINO backend tests    | `just test-unit-openvino -- <args>`    |
| Integration tests         | `just test-integration -- <args>`      |

## Before Pushing

CI runs `just lint` (ruff check, ruff format check, pyrefly with the baseline), the unit tests and
a per-task integration-test matrix (`just test-integration`, needs a GPU runner). Run these from
`libraries/getitune/` before every push; run the integration tests locally when the change affects
training, export or evaluation:

```bash
just ruff-fix   # apply ruff fixes and formatting
just lint       # same checks as CI: ruff + pyrefly --baseline=pyrefly-baseline.json
just test-unit -- <path to the tests you touched>
```

- **Never add ignores to make CI pass.** No `# pyrefly: ignore`, `# type: ignore`, `# noqa`,
  per-file ignores, or baseline edits just to silence a new error. Fix the cause: add a `None`
  guard that raises a clear error, narrow the type, correct the annotation, or change the code. An ignore is
  acceptable only for a proven false positive in third-party typing, with a one-line comment
  saying why.
- A new pyrefly error means a real typing problem or a missing guard until shown otherwise.
- Pyrefly skips files under hidden directories (such as `.claude/`), so do not run checks from a
  scratch worktree there.

## Conventions & Guardrails

- Use stdlib `logging` (`logging.getLogger(__name__)`), not `loguru`.
- Prefer `lightning.pytorch` over `pytorch_lightning` imports.
- Modern typing (`list[int]`, `X | None`), `pathlib.Path`, Google-style docstrings.
- Respect the `pyrefly` baseline (`libraries/getitune/pyrefly-baseline.json`) — do not regress.
- Keep the public API stable; `application/backend/` depends on it.
- Do not import from `application/`.
- Tests live in `libraries/getitune/tests/` (`unit/`, `integration/`); reuse
  fixtures under `libraries/getitune/tests/assets/` and do not commit datasets.
