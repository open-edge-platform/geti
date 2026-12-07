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
from getitune.backend.lightning.models.instance_segmentation.base import LightningInstanceSegModel
from getitune.backend.lightning.models.instance_segmentation.segmentors.dfine_seg import DFineSegS
from getitune.backend.lightning.models.utils.utils import InstanceData
from getitune.config.data import TileConfig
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


class DFineSeg(LightningInstanceSegModel):
    """D-FINE-seg S for GetiTune training, inference, and export."""

    pretrained_urls: ClassVar[dict[str, str]] = {
        "dfine_seg_s": "https://huggingface.co/ArgoSA/D-FINE-seg/resolve/main/dfine_seg_s_coco.pt",
    }
    input_size_multiplier = 32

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
        boxes = box_convert(boxes, in_fmt="cxcywh", out_fmt="xyxy").clamp(0, 1)

        masks = outputs["pred_masks"]
        height, width = masks.shape[-2:]
        masks = masks.gather(1, queries[..., None, None].expand(-1, -1, height, width))
        # The mask loss supervises only pixels within the instance box.
        x = (torch.arange(width, device=masks.device) + 0.5) / width
        y = (torch.arange(height, device=masks.device) + 0.5) / height
        x1, y1, x2, y2 = boxes.unsqueeze(-2).unbind(-1)
        inside_x = (x >= x1) & (x < x2)
        inside_y = (y >= y1) & (y < y2)
        masks = masks * (inside_x.unsqueeze(-2) & inside_y.unsqueeze(-1))
        return scores, boxes, labels, masks

    def _customize_outputs(
        self, outputs: list[InstanceData] | dict, inputs: SampleBatch
    ) -> PredictionBatch | BatchLoss:
        if self.training:
            return super()._customize_outputs(outputs, inputs)

        scores, boxes, labels, masks = self._select_predictions(cast("dict[str, Tensor]", outputs))
        predictions = []
        for index, info in enumerate(inputs.imgs_info or []):
            if info is None:
                msg = f"Image info is missing for sample {index}."
                raise ValueError(msg)
            height, width = info.img_shape
            orig_height, orig_width = info.ori_shape
            left, top, right, bottom = info.padding if info.ori_shape != info.img_shape else (0, 0, 0, 0)
            image_masks = masks[index : index + 1].float()
            if left or top or right or bottom:
                image_masks = f.interpolate(image_masks, (height, width), mode="bilinear", align_corners=False)
                image_masks = image_masks[..., top : height - bottom, left : width - right]
            image_masks = f.interpolate(image_masks, info.ori_shape, mode="bilinear", align_corners=False)[0]

            image_boxes = boxes[index]
            image_boxes = image_boxes * boxes.new_tensor([width, height, width, height])
            image_boxes -= boxes.new_tensor([left, top, left, top])
            content_height, content_width = height - top - bottom, width - left - right
            scale_y, scale_x = orig_height / content_height, orig_width / content_width
            image_boxes *= boxes.new_tensor([scale_x, scale_y, scale_x, scale_y])
            image_boxes = image_boxes.clamp(min=0).minimum(
                boxes.new_tensor([orig_width, orig_height, orig_width, orig_height]),
            )
            predictions.append(
                InstanceData(bboxes=image_boxes, labels=labels[index], scores=scores[index], masks=image_masks > 0.5),
            )
        return super()._customize_outputs(predictions, inputs)

    @property
    def _export_parameters(self) -> TaskLevelExportParameters:
        return super()._export_parameters.wrap(model_type="DETRInstSeg", iou_threshold=0.8)

    @property
    def _exporter(self) -> LightningModelExporter:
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
