"""VV Field Wide detector integration."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal

import numpy as np
import torch
from torch import nn
from torchvision import tv_tensors
from torchvision.ops import batched_nms

from getitune.backend.lightning.exporter.native import LightningModelExporter
from getitune.backend.lightning.models.base import DataInputParams, DefaultOptimizerCallable, DefaultSchedulerCallable
from getitune.backend.lightning.models.detection.base import LightningDetectionModel
from getitune.backend.lightning.models.detection.detectors.vv_field_network import (
    FieldWide,
    field_decode,
    field_loss,
    field_targets,
    load_field_release,
)
from getitune.config.data import TileConfig
from getitune.data.entity.base import BatchLoss
from getitune.data.entity.sample import PredictionBatch, SampleBatch
from getitune.metrics.fmeasure import MeanAveragePrecisionFMeasureCallable
from getitune.types.label import LabelInfoTypes

if TYPE_CHECKING:
    from lightning.pytorch.cli import LRSchedulerCallable, OptimizerCallable

    from getitune.backend.lightning.schedulers import LRSchedulerListCallable
    from getitune.metrics import MetricCallable


class VVField(LightningDetectionModel):
    """Fine-tune the VV Field Wide-Rank COCO detector."""

    pretrained_urls: ClassVar[dict[str, str]] = {
        "vv_field_wide_rank": "https://github.com/yvolokitin/volokitin-vision/releases/download/"
        "vv-field-coco80-v0.1.0/VV-COCO-wide-rank.zip",
    }
    input_size_multiplier = 32

    def __init__(
        self,
        label_info: LabelInfoTypes,
        data_input_params: DataInputParams | dict | None = None,
        model_name: Literal["vv_field_wide_rank"] = "vv_field_wide_rank",
        optimizer: OptimizerCallable = DefaultOptimizerCallable,
        scheduler: LRSchedulerCallable | LRSchedulerListCallable = DefaultSchedulerCallable,
        metric: MetricCallable = MeanAveragePrecisionFMeasureCallable,
        torch_compile: bool = False,
        tile_config: TileConfig = TileConfig(enable_tiler=False),
        pretrained: bool = True,
        pretrained_weights: str | Path | None = None,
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

    def _create_model(self, num_classes: int | None = None) -> FieldWide:
        return FieldWide(num_classes if num_classes is not None else self.num_classes)

    def load_pretrained(self, weights: str | Path | None = None) -> None:
        """Load the verified release and transfer matching class weights."""
        if weights is None:
            cache = Path(torch.hub.get_dir()) / "checkpoints" / "VV-COCO-wide-rank.zip"
            cache.parent.mkdir(parents=True, exist_ok=True)
            if not cache.exists():
                torch.hub.download_url_to_file(
                    self.pretrained_urls[self.model_name],
                    str(cache),
                    hash_prefix="24e6f95937aec7e9f69d16607e1432faa9e8151aa015c59a62d36cfcdce953c0",
                )
            weights = cache
        load_field_release(weights, self.model, self.label_info.label_names)

    def load_state_dict_incrementally(self, ckpt: dict[str, Any], *args: Any, **kwargs: Any) -> None:
        """Keep new classification heads when a checkpoint has no shared classes."""
        checkpoint_labels = ckpt.get("hyper_parameters", {}).get("label_info")
        if checkpoint_labels is not None:
            previous = self._dispatch_label_info(checkpoint_labels).label_names
            if set(previous).isdisjoint(self.label_info.label_names):
                self.register_load_state_dict_pre_hook(self.label_info.label_names, previous)
        super().load_state_dict_incrementally(ckpt, *args, **kwargs)

    def _customize_inputs(self, entity: SampleBatch) -> dict[str, Any]:
        return {"images": entity.images}

    def _customize_outputs(
        self, outputs: list[tuple[torch.Tensor, torch.Tensor]], inputs: SampleBatch
    ) -> PredictionBatch | BatchLoss:
        if self.training:
            height, width = inputs.images.shape[-2:]
            targets = []
            for boxes, labels in zip(inputs.bboxes, inputs.labels, strict=True):
                count = min(len(boxes), len(labels))
                targets.append(
                    field_targets(
                        boxes[:count].detach().cpu().numpy(),
                        labels[:count].detach().cpu().numpy(),
                        (height, width),
                        self.num_classes,
                    )
                )
            encoded = torch.from_numpy(np.stack(targets)).to(inputs.images.device)
            return BatchLoss({"loss": field_loss(outputs, encoded)})

        boxes, labels, scores = field_decode(outputs)
        results_boxes, results_labels, results_scores = [], [], []
        height, width = inputs.images.shape[-2:]
        for box, label, score, info in zip(boxes, labels, scores, inputs.imgs_info, strict=True):
            keep = batched_nms(box, score, label, 0.45)[:500]
            original_height, original_width = info.ori_shape
            kept_boxes = box[keep] * box.new_tensor(
                [original_width / width, original_height / height, original_width / width, original_height / height]
            )
            kept_boxes[:, 0::2].clamp_(0, original_width)
            kept_boxes[:, 1::2].clamp_(0, original_height)
            results_boxes.append(tv_tensors.BoundingBoxes(kept_boxes, format="XYXY", canvas_size=info.ori_shape))
            results_labels.append(label[keep])
            results_scores.append(score[keep])
        return PredictionBatch(
            images=inputs.images,
            imgs_info=inputs.imgs_info,
            bboxes=results_boxes,
            labels=results_labels,
            scores=results_scores,
        )

    def forward_for_tracing(self, inputs: torch.Tensor) -> dict[str, torch.Tensor]:
        """Return normalized boxes, labels and scores for model export."""
        boxes, labels, scores = field_decode(self.model(inputs))
        height, width = inputs.shape[-2:]
        boxes = boxes / boxes.new_tensor([width, height, width, height])
        return {"bboxes": boxes, "labels": labels, "scores": scores}

    @property
    def _exporter(self) -> LightningModelExporter:
        return LightningModelExporter(
            task_level_export_parameters=self._export_parameters,
            data_input_params=self.data_input_params,
            resize_mode="standard",
            swap_rgb=False,
            output_names=["bboxes", "labels", "scores"],
            onnx_export_configuration={
                "input_names": ["images"],
                "output_names": ["bboxes", "labels", "scores"],
                "dynamic_axes": {
                    "images": {0: "batch"},
                    "bboxes": {0: "batch"},
                    "labels": {0: "batch"},
                    "scores": {0: "batch"},
                },
                "opset_version": 18,
                "dynamo": False,
            },
        )

    def _reset_prediction_layer(self, num_classes: int) -> None:
        for head in self.model.heads:
            layer = head.detect[-1]
            head.detect[-1] = nn.Conv2d(layer.in_channels, num_classes, 1).to(layer.weight.device)
            nn.init.constant_(head.detect[-1].bias, -4.6)
            nn.init.normal_(head.detect[-1].weight, std=0.01)

    @property
    def _default_preprocessing_params(self) -> dict[str, DataInputParams]:
        return {"vv_field_wide_rank": DataInputParams(input_size=(640, 640), mean=(0.0, 0.0, 0.0), std=(1.0, 1.0, 1.0))}
