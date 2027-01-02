# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""GetiTune model for D-FINE-seg S."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, Literal, cast

import torch
from torch import Tensor
from torch.nn import functional as f
from torchvision.ops import box_convert

from getitune.backend.lightning.exporter.native import LightningModelExporter
from getitune.backend.lightning.models.base import DataInputParams, DefaultOptimizerCallable, DefaultSchedulerCallable
from getitune.backend.lightning.models.detection.d_fine import DFine
from getitune.backend.lightning.models.instance_segmentation.base import LightningInstanceSegModel
from getitune.backend.lightning.models.instance_segmentation.losses.dfine_seg_loss import mask_box_support
from getitune.backend.lightning.models.instance_segmentation.segmentors.dfine_seg import DFineSegS
from getitune.backend.lightning.models.utils.utils import InstanceData
from getitune.config.data import TileConfig
from getitune.data.entity.tile import TileBatchData
from getitune.metrics.fmeasure import MaskRLEMeanAPFMeasureCallable

if TYPE_CHECKING:
    from lightning.pytorch.cli import LRSchedulerCallable, OptimizerCallable

    from getitune.backend.lightning.schedulers import LRSchedulerListCallable
    from getitune.data.entity.base import BatchLoss
    from getitune.data.entity.sample import PredictionBatch, SampleBatch
    from getitune.metrics import MetricCallable
    from getitune.types import PathLike
    from getitune.types.export import TaskLevelExportParameters
    from getitune.types.label import LabelInfoTypes


_MASK_RESIZE_BYTES = 64 * 1024**2


class DFineSeg(LightningInstanceSegModel):
    """D-FINE-seg S for GetiTune training, inference, and export."""

    pretrained_urls: ClassVar[dict[str, str]] = {
        "dfine_seg_s": (
            "https://huggingface.co/ArgoSA/D-FINE-seg/resolve/"
            "b4e49688879619234b55207a20779abd4d5179d2/dfine_seg_s_coco.pt"
        ),
    }
    input_size_multiplier = 32
    _explain_error = "D-FINE-seg does not support explanations."

    def __init__(
        self,
        label_info: LabelInfoTypes,
        data_input_params: DataInputParams | dict | None = None,
        model_name: Literal["dfine_seg_s"] = "dfine_seg_s",
        optimizer: OptimizerCallable = DefaultOptimizerCallable,
        scheduler: LRSchedulerCallable | LRSchedulerListCallable = DefaultSchedulerCallable,
        metric: MetricCallable = MaskRLEMeanAPFMeasureCallable,
        torch_compile: bool = False,
        tile_config: TileConfig = TileConfig(enable_tiler=False),
        pretrained: bool = True,
        pretrained_weights: PathLike | None = None,
    ) -> None:
        super().__init__(
            label_info=label_info,
            data_input_params=data_input_params,
            model_name=model_name,
            optimizer=optimizer,
            scheduler=scheduler,
            metric=metric,
            torch_compile=torch_compile,
            tile_config=tile_config,
            pretrained=pretrained,
            pretrained_weights=pretrained_weights,
        )

    @property
    def _default_preprocessing_params(self) -> DataInputParams:
        return DataInputParams(input_size=(640, 640), mean=(0.0, 0.0, 0.0), std=(1.0, 1.0, 1.0))

    def _create_model(self, num_classes: int | None = None) -> DFineSegS:
        return DFineSegS(self.num_classes if num_classes is None else num_classes, self.data_input_params.input_size)

    def _customize_inputs(self, entity: SampleBatch) -> dict[str, Any]:
        super()._customize_inputs(entity)
        images = cast("Tensor", entity.images)
        if not self.training:
            return {"images": images}

        height, width = images.shape[-2:]
        scale = images.new_tensor([width, height, width, height])
        if entity.bboxes is None or entity.labels is None or entity.masks is None:
            msg = "D-FINE-seg training requires bounding boxes, labels, and instance masks."
            raise ValueError(msg)

        targets = []
        for boxes, labels, masks in zip(entity.bboxes, entity.labels, entity.masks, strict=True):
            boxes_cxcywh = box_convert(boxes.as_subclass(Tensor), in_fmt=boxes.format.value.lower(), out_fmt="cxcywh")
            padded_masks = f.pad(masks.as_subclass(Tensor), (0, width - masks.shape[-1], 0, height - masks.shape[-2]))
            targets.append({"boxes": boxes_cxcywh / scale, "labels": labels, "masks": padded_masks})
        return {"images": images, "targets": targets, "return_loss": True}

    @staticmethod
    def _select_predictions(outputs: dict[str, Tensor]) -> tuple[Tensor, Tensor, Tensor, Tensor]:
        logits = outputs["pred_logits"]
        scores, indices = logits.sigmoid().flatten(1).topk(100, dim=1)
        queries = indices // logits.shape[-1]
        labels = indices % logits.shape[-1]
        boxes = outputs["pred_boxes"].gather(1, queries[..., None].expand(-1, -1, 4))

        masks = outputs["pred_masks"]
        height, width = masks.shape[-2:]
        masks = masks.gather(1, queries[..., None, None].expand(-1, -1, height, width))
        # The mask loss supervises only pixels within the instance box.
        masks = masks * mask_box_support(boxes, height, width)
        boxes = box_convert(boxes, in_fmt="cxcywh", out_fmt="xyxy").clamp(0, 1)
        return scores, boxes, labels, masks

    def forward_explain(self, inputs: SampleBatch) -> PredictionBatch:
        """Report that D-FINE-seg has no explanation head."""
        raise NotImplementedError(self._explain_error)

    def predict_step(
        self, batch: SampleBatch | TileBatchData, batch_idx: int, dataloader_idx: int = 0
    ) -> PredictionBatch:
        """Filter regular predictions before restoring masks to the original resolution."""
        if self.explain_mode or isinstance(batch, TileBatchData):
            return super().predict_step(batch, batch_idx, dataloader_idx)
        outputs = self.model(**self._customize_inputs(batch))
        return self._postprocess(outputs, batch, self.best_confidence_threshold)

    @staticmethod
    def _restore_masks(
        masks: Tensor, input_size: tuple[int, int], original_size: tuple[int, int], padding: tuple[int, int, int, int]
    ) -> Tensor:
        height, width = input_size
        left, top, right, bottom = padding
        # Keep each FP32 interpolation below 64 MiB, apart from the single-mask minimum.
        pixels = max(height * width, original_size[0] * original_size[1])
        chunk_size = max(1, _MASK_RESIZE_BYTES // (4 * pixels))
        restored = masks.new_empty((len(masks), *original_size), dtype=torch.bool)
        for start in range(0, len(masks), chunk_size):
            chunk = masks[None, start : start + chunk_size].float()
            if any(padding):
                chunk = f.interpolate(chunk, input_size, mode="bilinear", align_corners=False)
                chunk = chunk[..., top : height - bottom, left : width - right]
            chunk = f.interpolate(chunk, original_size, mode="bilinear", align_corners=False)
            restored[start : start + chunk_size] = chunk[0] > 0.5
        return restored

    def _customize_outputs(
        self, outputs: list[InstanceData] | dict, inputs: SampleBatch
    ) -> PredictionBatch | BatchLoss:
        if self.training:
            return super()._customize_outputs(outputs, inputs)

        return self._postprocess(cast("dict[str, Tensor]", outputs), inputs)

    def _postprocess(
        self, outputs: dict[str, Tensor], inputs: SampleBatch, score_threshold: float | None = None
    ) -> PredictionBatch:
        scores, boxes, labels, masks = self._select_predictions(outputs)
        predictions = []
        for index, info in enumerate(inputs.imgs_info or []):
            if info is None:
                msg = f"Image info is missing for sample {index}."
                raise ValueError(msg)
            height, width = info.img_shape
            orig_height, orig_width = info.ori_shape
            left, top, right, bottom = info.padding if info.ori_shape != info.img_shape else (0, 0, 0, 0)
            image_boxes, image_scores = boxes[index], scores[index]
            image_labels, image_masks = labels[index], masks[index]
            if score_threshold is not None:
                keep = image_scores > score_threshold
                image_boxes, image_scores = image_boxes[keep], image_scores[keep]
                image_labels, image_masks = image_labels[keep], image_masks[keep]
            image_masks = self._restore_masks(image_masks, info.img_shape, info.ori_shape, (left, top, right, bottom))
            image_boxes = image_boxes * boxes.new_tensor([width, height, width, height])
            image_boxes -= boxes.new_tensor([left, top, left, top])
            content_height, content_width = height - top - bottom, width - left - right
            scale_y, scale_x = orig_height / content_height, orig_width / content_width
            image_boxes *= boxes.new_tensor([scale_x, scale_y, scale_x, scale_y])
            image_boxes = image_boxes.clamp(min=0).minimum(
                boxes.new_tensor([orig_width, orig_height, orig_width, orig_height]),
            )
            predictions.append(
                InstanceData(bboxes=image_boxes, labels=image_labels, scores=image_scores, masks=image_masks),
            )
        return cast("PredictionBatch", super()._customize_outputs(predictions, inputs))

    @property
    def _optimization_config(self) -> dict[str, Any]:
        return {
            **DFine.get_ptq_config(),
            "ignored_scope": {"patterns": [r".*mask_decoder.*", r".*mask_head.*"]},
        }

    @property
    def _export_parameters(self) -> TaskLevelExportParameters:
        return super()._export_parameters.wrap(model_type="DETRInstSeg", nms_execute=False)

    @property
    def _exporter(self) -> LightningModelExporter:
        if self.explain_mode:
            raise NotImplementedError(self._explain_error)
        return LightningModelExporter(
            task_level_export_parameters=self._export_parameters,
            data_input_params=self.data_input_params,
            resize_mode="standard",
            swap_rgb=False,
            via_onnx=False,
            output_names=["boxes", "labels", "masks"],
            onnx_export_configuration={
                "input_names": ["images"],
                "output_names": ["boxes", "labels", "masks"],
                "dynamic_axes": {"images": {0: "batch"}},
                "dynamo": False,
                "opset_version": 18,
            },
        )

    def forward_for_tracing(self, inputs: Tensor) -> dict[str, Tensor]:
        """Return batched pixel-space boxes and full-image masks for ModelAPI."""
        scores, boxes, labels, masks = self._select_predictions(self.model(inputs))
        height, width = inputs.shape[-2:]
        boxes = boxes * boxes.new_tensor([width, height, width, height])
        return {"boxes": torch.cat((boxes, scores[..., None]), dim=-1), "labels": labels, "masks": masks}
