# Geti Library Agent Guide

Component guide for `libraries/getitune/` — the `getitune` Python package (the Geti training
library). Read this together with the repo-wide `../../AGENTS.md` and the matching
skill `.agents/skills/geti-library-dev/`.

## What This Component Is

- `getitune` is a low-code transfer-learning computer-vision library.
- It is published to PyPI and consumed by `application/backend/` as an editable
  `uv` source with the `getitune[cpu|xpu|cuda]` extras.
- Python 3.11+, PyTorch, PyTorch Lightning, OpenVINO, Datumaro.

## Terminology

Several terms mean different things in the library and in `application/`. Use them as defined
here; the sections below give the details.

| Term                  | Meaning in this library                                                                                                                       | Not to be confused with                                                                                       |
| --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| backend               | A compute/framework implementation under `src/getitune/backend/` (`lightning`, `openvino`, `huggingface`, `ultralytics`).                     | `application/backend/`, the FastAPI service. Say "Geti backend" or "application backend" for that.             |
| recipe                | Lightning-CLI YAML under `recipe/<task>/` that fully configures one model: `class_path`, data, callbacks, overrides, and optional `backend`. | A model manifest. The library has no manifests per model.                                                     |
| model name            | The recipe file stem (`yolox_s`), as returned by `list_models()` and accepted by `create_engine(model=...)`. Can repeat across tasks.        | The model class name (`YOLOX`) or the manifest `id`.                                                          |
| model manifest        | Geti backend YAML in `application/backend/app/supported_models/manifests/`, surfaced through `/api/model_architectures`.                     | A recipe or the benchmark manifest.                                                                           |
| manifest `id`         | Backend model identifier (`image-classification-vit-tiny`), mapped to a recipe path by `RecipeResolver.TEMPLATE_ID_MAPPING`.                 | A model name. Renaming a recipe breaks this mapping.                                                          |
| benchmark manifest    | `benchmark_manifest.yaml`: model names, datasets, scenarios, and accuracy criteria for CI benchmark runs only.                                 | A model manifest.                                                                                             |
| engine                | An `Engine` subclass that runs `train`/`test`/`predict`/`export` for one backend (`LightningEngine`, `OVEngine`, …), built by `create_engine`. | The model. An engine owns a model and a `DataModule`.                                                         |
| model (class)         | A trainable PyTorch module, e.g. `LightningModel` subclasses, or an inference wrapper (`OVModel`) for exported files.                         | A trained checkpoint or exported IR. Call those "checkpoint" and "exported model".                            |
| exported model        | An artifact written by `export`: OpenVINO IR (`.xml` + `.bin`) or ONNX, at `Precision.FP32` or `FP16` (`ExportFormat`, `Precision`).         | An optimized model: an INT8 IR produced by `OVEngine.optimize()` (NNCF post-training quantization).           |
| task / task type      | A `TaskType` value (`DETECTION`, `INSTANCE_SEGMENTATION`, …). Model code and recipes are organized by it.                                     | A Geti project task in the application.                                                                       |
| label info            | `LabelInfo`: label names, groups, and ids that the model is built with.                                                                       | Annotations, which live in the dataset.                                                                       |
| tile config / tiling  | `TileConfig` (`enable_tiler`, tile size, overlap) passed to the `DataModule` and to Lightning models.                                                            | `capabilities.tiling` in a model manifest, which only tells the Geti backend that the model supports tiling. |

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
instance segmentation (semantic segmentation has a tile path too). The **Lightning** backend
supports it, and OpenVINO can evaluate tiled detection and instance segmentation models. The
Hugging Face and Ultralytics backends do not: their models have no `tile_config` and no
`forward_tiles`. For the data flow, tile merging, mask memory, export metadata, recipes, the
`capabilities.tiling` manifest flag and how to add tiling to a model, use the
`geti-library-tiling-dev` skill (`skills/getitune/geti-library-tiling-dev/`).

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

## Engineering Rules

Ruff and pyrefly already enforce style, docstrings, annotations, pathlib, and banned patterns such
as `assert` in `src/`; these rules cover what the linters cannot. Follow the codebase where it
consistently does something different, and do not refactor unrelated code to match these rules.

### Design

- Before writing code, check whether it needs to exist, then whether getitune, PyTorch, Lightning,
  Datumaro, or OpenVINO already provides it. Do not add a dependency without asking.
- Abstract on the third repetition, not the first. A model's code path should be followable from
  its recipe `class_path` in a few files.
- Extend by adding a model class, recipe, or backend, not by growing `if/elif` chains on model
  name, task, or backend.
- Python 3.11 is the minimum: `X | None`, `list[int]`, `Self`, and `StrEnum` are fine; PEP 695
  generics and `type` aliases (3.12+) are not.
- Avoid new `Any` where a precise type works; it is acceptable at Lightning and jsonargparse seams.
- Raise built-in exceptions (`ValueError`, `TypeError`, `RuntimeError`) with an actionable message
  and chain with `raise ... from exc`. Do not introduce exception hierarchies.
- Use stdlib `logging` (`logging.getLogger(__name__)`), never `print` or `loguru`.
- Prefer `lightning.pytorch` over `pytorch_lightning` imports.
- Do not import from `application/`.

### Public API and compatibility

- getitune is published to PyPI and `application/backend/` depends on it. Before changing a public
  signature, recipe key, or hyperparameter name, grep `application/backend/` (especially
  `GetiConfigConverter`, `RecipeResolver`, and the model manifests) and update it in the same PR.
- Do not change default hyperparameters, augmentations, or metric definitions as a side effect.
  They move benchmark accuracy; call such changes out explicitly in the PR.
- Do not drop functionality from upstream model code you port without agreement. Keep its license
  attribution and keep the diff against upstream small so it can be re-synced.
- Respect the `pyrefly` baseline (`pyrefly-baseline.json`); do not regress it.

### Devices and performance

- Code must run on CPU, CUDA, and XPU. No `.cuda()`, `torch.cuda.*`, or hard-coded device strings;
  take the device from the inputs or the Lightning module.
- Import optional backends (ultralytics, transformers) lazily or behind the existing `try/except`
  guard; never fail at import time.
- In training and inference hot paths, avoid per-sample Python loops and host syncs (`.item()`,
  `.cpu()`, `.numpy()`) inside the step.

### Export and inference parity

- When you change `forward` or post-processing, check `forward_for_tracing`, the exporter, and the
  OpenVINO model wrapper. PyTorch and exported IR results must still match.

### Tests

- Tests live in `tests/` (`unit/` mirrors the source tree, `integration/`). Reuse fixtures under
  `tests/assets/` and do not commit datasets.
- New non-trivial logic gets a test that would fail without the change. Do not write tests that
  only check that a call happened.
- Use small synthetic tensors and compare floats with tolerances.
- Mock only expensive or external things (weight downloads, accelerators), not getitune internals.
- Before reporting work as done, run `just lint` and the relevant `just test-unit*` target, and
  state what was not run.
