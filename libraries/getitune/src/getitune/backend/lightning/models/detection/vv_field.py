"""VV Field Wide detector integration."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Literal, cast

import numpy as np
import torch
from torch import nn
from torchvision import tv_tensors
from torchvision.ops import batched_nms

from getitune.backend.lightning.exporter.native import LightningModelExporter
from getitune.backend.lightning.models.base import DataInputParams, DefaultOptimizerCallable, DefaultSchedulerCallable
from getitune.backend.lightning.models.detection.base import LightningDetectionModel
from getitune.backend.lightning.models.detection.detectors.vv_field_network import (
    FieldHead,
    FieldV04,
    FieldV04Head,
    FieldWide,
    field_decode,
    field_loss,
    field_targets,
    field_v04_decode,
    field_v04_loss,
    field_v04_targets,
    field_v04_valid_sizes,
    load_field_release,
    load_field_v04,
)
from getitune.config.data import TileConfig
from getitune.data.entity.base import BatchLoss, ImageInfo
from getitune.data.entity.sample import PredictionBatch, SampleBatch
from getitune.metrics.fmeasure import MeanAveragePrecisionFMeasureCallable
from getitune.types.export import TaskLevelExportParameters
from getitune.types.label import LabelInfoTypes

if TYPE_CHECKING:
    from lightning.pytorch.cli import LRSchedulerCallable, OptimizerCallable

    from getitune.backend.lightning.models.utils.utils import InstanceData
    from getitune.backend.lightning.schedulers import LRSchedulerListCallable
    from getitune.metrics import MetricCallable
    from getitune.types import PathLike


class VVField(LightningDetectionModel):
    """Fine-tune the VV Field Wide-Rank COCO detector."""

    pretrained_urls: ClassVar[dict[str, str]] = {
        "vv_field_wide_rank": "https://github.com/yvolokitin/volokitin-vision/releases/download/"
        "vv-field-coco80-v0.1.0/VV-COCO-wide-rank.zip",
        "vv_field_v04": "https://github.com/yvolokitin/volokitin-vision/releases/download/"
        "vv-field-coco80-v0.4.0/VV-Field-v0.4.0.pt",
    }
    input_size_multiplier = 32

    def __init__(
        self,
        label_info: LabelInfoTypes,
        data_input_params: DataInputParams | dict | None = None,
        model_name: Literal["vv_field_wide_rank", "vv_field_v04"] = "vv_field_wide_rank",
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

    def _create_model(self, num_classes: int | None = None) -> FieldWide | FieldV04:
        classes = num_classes if num_classes is not None else self.num_classes
        if self.model_name == "vv_field_v04":
            model = FieldV04(classes)
            model.requires_grad_(False)
            model.heads.requires_grad_(True)
            return model
        return FieldWide(classes)

    def load_pretrained(self, weights: PathLike | None = None) -> None:
        """Load the verified release and transfer matching class weights."""
        if self.model_name == "vv_field_v04":
            if weights is None:
                cache = Path(torch.hub.get_dir()) / "checkpoints" / "VV-Field-v0.4.0.pt"
                cache.parent.mkdir(parents=True, exist_ok=True)
                if not cache.exists():
                    torch.hub.download_url_to_file(
                        self.pretrained_urls[self.model_name],
                        str(cache),
                        hash_prefix="04769bcb49dfffccb0081fcc6a8f95f6abd0e635fd5ff35c2c791886eb8b0ec8",
                    )
                weights = cache
            if not isinstance(self.model, FieldV04):
                raise TypeError(self.model)
            load_field_v04(Path(weights), self.model, self.label_info.label_names)
            return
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
        if not isinstance(self.model, FieldWide):
            raise TypeError(self.model)
        load_field_release(Path(weights), self.model, self.label_info.label_names)

    def load_state_dict_incrementally(self, ckpt: dict[str, Any], *args: object, **kwargs: object) -> None:
        """Keep new classification heads when a checkpoint has no shared classes."""
        checkpoint_labels = ckpt.get("hyper_parameters", {}).get("label_info")
        if checkpoint_labels is not None:
            previous = self._dispatch_label_info(checkpoint_labels).label_names
            if set(previous).isdisjoint(self.label_info.label_names):
                self.register_load_state_dict_pre_hook(self.label_info.label_names, previous)
        super().load_state_dict_incrementally(ckpt, *args, **kwargs)

    def _customize_inputs(self, entity: SampleBatch) -> dict[str, Any]:
        if self.training and self.model_name == "vv_field_v04":
            self.model.eval()
        return {"images": entity.images}

    @staticmethod
    def _batch_data(inputs: SampleBatch) -> tuple[torch.Tensor, list[ImageInfo]]:
        if not isinstance(inputs.images, torch.Tensor) or inputs.imgs_info is None:
            msg = "VV Field requires a tensor image batch and image metadata"
            raise ValueError(msg)
        infos = []
        for info in inputs.imgs_info:
            if info is None:
                msg = "VV Field requires image metadata for every sample"
                raise ValueError(msg)
            infos.append(info)
        return inputs.images, infos

    def _customize_outputs(
        self, outputs: list[InstanceData] | dict | None, inputs: SampleBatch
    ) -> PredictionBatch | BatchLoss:
        if not isinstance(outputs, list):
            raise TypeError(outputs)
        predictions = cast("list[tuple[torch.Tensor, torch.Tensor]]", outputs)
        if self.model_name == "vv_field_v04":
            return self._customize_v04_outputs(predictions, inputs)
        images, infos = self._batch_data(inputs)
        if self.training:
            if inputs.bboxes is None or inputs.labels is None:
                msg = "VV Field training requires bounding boxes and labels"
                raise ValueError(msg)
            height, width = images.shape[-2:]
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
            encoded = torch.from_numpy(np.stack(targets)).to(images.device)
            return BatchLoss({"loss": field_loss(predictions, encoded)})

        boxes, labels, scores = field_decode(predictions)
        results_boxes, results_labels, results_scores = [], [], []
        height, width = images.shape[-2:]
        bbox_factory = cast("Callable[..., tv_tensors.BoundingBoxes]", tv_tensors.BoundingBoxes)
        for box, label, score, info in zip(boxes, labels, scores, infos, strict=True):
            keep = batched_nms(box, score, label, 0.45)[:500]
            original_height, original_width = info.ori_shape
            kept_boxes = box[keep] * box.new_tensor(
                [original_width / width, original_height / height, original_width / width, original_height / height]
            )
            kept_boxes[:, 0::2].clamp_(0, original_width)
            kept_boxes[:, 1::2].clamp_(0, original_height)
            results_boxes.append(bbox_factory(kept_boxes, format="XYXY", canvas_size=info.ori_shape))
            results_labels.append(label[keep])
            results_scores.append(score[keep])
        return PredictionBatch(
            images=inputs.images,
            imgs_info=inputs.imgs_info,
            bboxes=results_boxes,
            labels=results_labels,
            scores=results_scores,
        )

    def _customize_v04_outputs(
        self, outputs: list[tuple[torch.Tensor, torch.Tensor]], inputs: SampleBatch
    ) -> PredictionBatch | BatchLoss:
        images, infos = self._batch_data(inputs)
        height, width = images.shape[-2:]
        valid_sizes = [
            (height - info.padding[1] - info.padding[3], width - info.padding[0] - info.padding[2]) for info in infos
        ]
        if self.training:
            if inputs.bboxes is None or inputs.labels is None:
                msg = "VV Field training requires bounding boxes and labels"
                raise ValueError(msg)
            encoded = []
            for boxes, labels, size in zip(inputs.bboxes, inputs.labels, valid_sizes, strict=True):
                count = min(len(boxes), len(labels))
                encoded.append(
                    field_v04_targets(
                        boxes[:count].detach().cpu().numpy(),
                        labels[:count].detach().cpu().numpy(),
                        (height, width),
                        size,
                    )
                )
            max_rows = max(32, *(len(rows) for _, rows in encoded))
            masks = torch.from_numpy(np.stack([mask for mask, _ in encoded])).to(images.device)
            rows = np.zeros((len(encoded), max_rows, 8), dtype=np.float32)
            for index, (_, targets) in enumerate(encoded):
                rows[index, : len(targets)] = targets
            return BatchLoss({"loss": field_v04_loss(outputs, masks, torch.from_numpy(rows).to(images.device))})

        sizes = outputs[0][0].new_tensor([(size[1], size[0]) for size in valid_sizes])
        boxes, labels, scores = field_v04_decode(outputs, valid_sizes=sizes)
        result_boxes, result_labels, result_scores = [], [], []
        bbox_factory = cast("Callable[..., tv_tensors.BoundingBoxes]", tv_tensors.BoundingBoxes)
        for box, label, score, info, size in zip(boxes, labels, scores, infos, valid_sizes, strict=True):
            keep = batched_nms(box, score, label, 0.55)[:100]
            original_height, original_width = info.ori_shape
            scaled = box[keep] * box.new_tensor(
                [
                    original_width / size[1],
                    original_height / size[0],
                    original_width / size[1],
                    original_height / size[0],
                ]
            )
            scaled[:, 0::2].clamp_(0, original_width)
            scaled[:, 1::2].clamp_(0, original_height)
            result_boxes.append(bbox_factory(scaled, format="XYXY", canvas_size=info.ori_shape))
            result_labels.append(label[keep])
            result_scores.append(score[keep])
        return PredictionBatch(
            images=inputs.images,
            imgs_info=inputs.imgs_info,
            bboxes=result_boxes,
            labels=result_labels,
            scores=result_scores,
        )

    def forward_for_tracing(self, inputs: torch.Tensor) -> dict[str, torch.Tensor]:
        """Return normalized boxes, labels and scores for model export."""
        boxes, labels, scores = (
            field_v04_decode(self.model(inputs), valid_sizes=field_v04_valid_sizes(inputs))
            if self.model_name == "vv_field_v04"
            else field_decode(self.model(inputs))
        )
        height, width = inputs.shape[-2:]
        boxes = boxes / boxes.new_tensor([width, height, width, height])
        return {"bboxes": boxes, "labels": labels, "scores": scores}

    @property
    def _exporter(self) -> LightningModelExporter:
        return LightningModelExporter(
            task_level_export_parameters=self._export_parameters,
            data_input_params=self.data_input_params,
            resize_mode="fit_to_window" if self.model_name == "vv_field_v04" else "standard",
            pad_value=114 if self.model_name == "vv_field_v04" else 0,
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

    @property
    def _export_parameters(self) -> TaskLevelExportParameters:
        parameters = super()._export_parameters
        if self.model_name == "vv_field_v04":
            return parameters.wrap(iou_threshold=0.55, nms_execute=True, nms_max_predictions=100)
        return parameters

    def _reset_prediction_layer(self, num_classes: int) -> None:
        if self.model_name == "vv_field_v04":
            if not isinstance(self.model, FieldV04):
                raise TypeError(self.model)
            for module in self.model.heads:
                head = cast("FieldV04Head", module)
                layer = head.semantic[-1]
                if not isinstance(layer, nn.Conv2d):
                    raise TypeError(layer)
                replacement = nn.Conv2d(layer.in_channels, num_classes, 1).to(layer.weight.device)
                head.semantic[-1] = replacement
                if replacement.bias is not None:
                    nn.init.constant_(replacement.bias, -5.0)
                nn.init.normal_(replacement.weight, std=0.01)
            return
        if not isinstance(self.model, FieldWide):
            raise TypeError(self.model)
        for module in self.model.heads:
            head = cast("FieldHead", module)
            layer = head.detect[-1]
            if not isinstance(layer, nn.Conv2d):
                raise TypeError(layer)
            replacement = nn.Conv2d(layer.in_channels, num_classes, 1).to(layer.weight.device)
            head.detect[-1] = replacement
            if replacement.bias is not None:
                nn.init.constant_(replacement.bias, -4.6)
            nn.init.normal_(replacement.weight, std=0.01)

    @property
    def _default_preprocessing_params(self) -> dict[str, DataInputParams]:
        params = DataInputParams(input_size=(640, 640), mean=(0.0, 0.0, 0.0), std=(1.0, 1.0, 1.0))
        return {"vv_field_wide_rank": params, "vv_field_v04": params}
