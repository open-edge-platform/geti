---
name: geti-library-tiling-dev
description: Work on image tiling in `libraries/getitune/`, the Geti training library. Use when changing or debugging tile datasets, `TileConfig`, `forward_tiles`, tile merging (`DetectionTileMerge`, `InstanceSegTileMerge`, `SegmentationTileMerge`), RLE mask memory, tile export metadata, `_tile.yaml` recipes, or the `capabilities.tiling` flag in the Geti backend model manifests, or when adding tiling to a model.
---

# Geti Library Tiling Development

Tiling splits a large image into overlapping tiles for training and inference of
detection and instance segmentation (semantic segmentation has a tile path too).
Only the **Lightning** backend supports it for training. OpenVINO can evaluate
tiled detection and instance segmentation models (`OVSegmentationModel` has no
tiled path). The Hugging Face and Ultralytics backends do not support it: their
models have no `tile_config` and no `forward_tiles`, and the Ultralytics
configurator defaults tiling off (`enable_tiler=False`).

Set up and validate with the `geti-library-dev` skill. Paths below are relative to
`libraries/getitune/src/getitune/` unless noted.

## How tiling flows

1. **Config**: `TileConfig` (`config/data.py`). `adapt_tile_config` (`data/utils/`,
   called from `data/module.py`) picks tile size and overlap from the training data
   when adaptive tiling is on.
2. **Training tiles**: a dataset transform on the train subset cuts tiles with the
   tilers in `libraries/getidata/src/getidata/tiling/tilers.py`. Keep 20 MP images
   cheap: avoid full-image dense copies (especially masks) and extra decodes.
3. **Val/test tiles**: `TileDetTestDataset`, `TileInstSegTestDataset` and
   `TileSemanticSegTestDataset` (`data/dataset/tile.py`) yield the tile entities of
   one image. Their `collate_fn` groups them into a `TileBatchData` subclass
   (`data/entity/tile.py`), so one batch holds all tiles of one image. Ground truth
   stays in the original image space; do not rescale it with the tiles.
4. **Inference and merge**: the Lightning model's `forward_tiles`
   (`backend/lightning/models/*/base.py`) runs the tiles in chunks and merges them
   with `DetectionTileMerge`, `InstanceSegTileMerge` or `SegmentationTileMerge`
   (`backend/lightning/tools/tile_merge.py`). Detection and semantic segmentation
   collect the chunk results and call `merge`; instance segmentation merges
   incrementally (`add` per chunk, then `finalize`). To bound memory at 20 MP,
   instance masks are kept as tight per-tile crop RLEs (`_instance_crops`) until
   NMS has dropped duplicates; only the survivors are pasted into full-image masks,
   as dense `Mask` or as `RLEMasks` when that would exceed `MAX_DENSE_MASK_BYTES`.
   `as_rle` (`data/utils/structures/mask/mask_util.py`) only serializes an existing
   mask structure for metrics. `OVDetectionModel` and `OVInstanceSegmentationModel`
   have their own `forward_tiles` for evaluating exported models.
5. **Export**: `TaskLevelExportParameters.tile_config` (`types/export.py`) writes
   `tile_size`, `tiles_overlap`, `max_pred_number`, `tile_iou_threshold` and
   `tile_with_full_img` into the exported `model_info`. Model API's tiler reads
   them and tiles at inference time. `tile_iou_threshold` is separate from
   `iou_threshold` (the model's own NMS); without it Model API falls back to
   `iou_threshold`. Without `tile_with_full_img`, Model API defaults to `True`,
   while the Geti app runs such older exports with `False`. A model
   class takes part only if it has a `tile_config` init parameter
   (`can_pass_tile_config` in `utils/utils.py`). The instance segmentation
   mask-crop path depends on the pinned `openvino-model-api` version.

## Add tiling to a Lightning model

OpenVINO models get their `tile_config` from the datamodule and use the Model API
tilers, so they take no constructor argument.

1. Accept `tile_config: TileConfig = TileConfig(enable_tiler=False)` in the model
   `__init__` and pass it to the base class; the task base class provides
   `forward_tiles` and the export metadata.
   Done when: `can_pass_tile_config(<ModelClass>)` returns `True`.
2. Add `recipe/<task>/<model>_tile.yaml`. Detection and semantic segmentation
   recipes point `data` at `recipe/_base_/data/detection_tile.yaml` or
   `semantic_segmentation_tile.yaml`. Instance segmentation recipes keep
   `data: ../_base_/data/instance_segmentation.yaml` and enable tiling through
   `overrides.data.tile_config`. Tiling does not work with mosaic or mixup
   scheduling, so leave out `AugmentationSchedulerCallback`.
   Done when: `list_models(task=...)` lists the new recipe.
3. Geti application (detection and instance segmentation only, the tasks with
   supported-model manifests that expose tiling): set `capabilities.tiling` in
   `application/backend/app/supported_models/manifests/<task>/<model>.yaml`. The
   task `base.yaml` defaults it to `true` and a model overrides it with `false`.
   When it is `false`, `training_configuration_service.py` strips the tiling
   parameters from the training configuration.
   Done when: the manifest flag matches whether the model supports tiling.
4. Test with images much larger than the tile size (the assets in `tests/assets/`
   are small), and check memory as well as accuracy.
   Done when: tiled results are close to a non-tiled run and peak memory stays
   bounded on a 20 MP image.

## Checks

- Existing unit tests: `tests/unit/data/dataset/test_tile*.py`,
  `tests/unit/data/utils/test_adapt_tile_config.py` and, for OpenVINO
  `forward_tiles`, `tests/unit/backend/openvino/models/test_detection.py` and
  `test_instance_segmentation.py`. Add tests next to these when you change tiling.
- Run `just test-unit -- <path>` and `just lint` from `libraries/getitune/`.
