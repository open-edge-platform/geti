# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast
from uuid import UUID

from loguru import logger

from app.models.system import DeviceInfo
from app.models.training_configuration.augmentation import Tiling

if TYPE_CHECKING:
    import numpy as np
    from model_api.models import Model
    from model_api.models.result import Result
    from model_api.tilers import Tiler

MODELAPI_NSTREAMS = os.getenv("MODELAPI_NSTREAMS", "2")


@dataclass(frozen=True)
class LoadedModelHandle:
    """
    Holds a loaded Model API model together with the identifiers used to load it.

    ``model`` is always the plain Model API model (threshold changes, adapter access and unloading go through it).
    ``tiler`` wraps the same model when the model was exported with tiling and must be used to run inference.
    """

    model_id: UUID
    variant_id: UUID
    device: DeviceInfo
    model: "Model"
    loaded_at: datetime
    tiler: "Tiler | None" = None

    def infer_batch(self, images: "list[np.ndarray]") -> "list[Result]":
        """Run inference on RGB images, tiled when the model was exported with tiling."""
        if self.tiler is None:
            return self.model.infer_batch(images)
        return [self.tiler(image) for image in images]


class ModelLoader:
    """
    Responsible for loading and unloading OpenVINO models via Model API.

    This is a low-level utility shared by higher-level services (e.g. ActiveModelService, InferenceServer).
    It owns the lifecycle of the native OpenVINO objects and ensures they are properly released on unload.
    """

    @staticmethod
    def load(model_id: UUID, variant_id: UUID, model_xml_path: Path, device: DeviceInfo) -> LoadedModelHandle:
        """
        Load a model from an OpenVINO IR file onto the given device.

        Args:
            model_id: The identifier of the model to load.
            variant_id: The identifier of the variant to load the model from.
            model_xml_path: Path to the .xml model file (the .bin must be alongside it).
            device: The device to load the model on.

        Returns:
            A LoadedModelHandle containing the ready-to-use Model API model.
        """
        from model_api.adapters import OpenvinoAdapter, create_core
        from model_api.models import Model

        logger.info("Loading model '{}' on device '{}'", model_xml_path, device)
        ie = create_core()
        adapter = OpenvinoAdapter(
            ie,
            str(model_xml_path),
            device=device.as_openvino,
            max_num_requests=int(MODELAPI_NSTREAMS),
        )
        model = Model.create_model(adapter)
        return LoadedModelHandle(
            model_id=model_id,
            variant_id=variant_id,
            device=device,
            model=model,
            loaded_at=datetime.now(),
            tiler=ModelLoader._create_tiler(model),
        )

    @staticmethod
    def _create_tiler(model: "Model") -> "Tiler | None":
        """
        Wrap the model in the tiler of its task if the IR was exported with tiling.

        The tiler reads ``tile_size``, ``tiles_overlap``, ``tile_iou_threshold`` and the other tile settings from the
        IR. It runs in async mode, which keeps several tiles of one frame in flight at once. That helps on devices
        that overlap requests; on CPU one request already uses every core, so it is as fast as sync mode there.
        The call still returns only when the whole frame is done.
        """
        from model_api.models import DetectionModel, InstanceSegmentationModel, SegmentationModel
        from model_api.tilers import DetectionTiler, InstanceSegmentationTiler, SemanticSegmentationTiler

        try:
            model_info = model.inference_adapter.get_rt_info(["model_info"]).astype(dict)
        except RuntimeError:  # the IR has no model_info
            return None
        if "tile_size" not in model_info:
            return None

        if isinstance(model, InstanceSegmentationModel):
            tiler_cls = InstanceSegmentationTiler
        elif isinstance(model, DetectionModel):
            tiler_cls = DetectionTiler
        elif isinstance(model, SegmentationModel):
            tiler_cls = SemanticSegmentationTiler
        else:
            logger.warning("Model {} has tile settings but no tiler for its type; running it untiled", type(model))
            return None

        # IRs exported before these keys existed were trained and evaluated with the values below. Model API would
        # use other defaults: the full-image tile on, and the model's own NMS IoU (0.8 for RF-DETR) for the merge.
        legacy_defaults = {
            "tile_with_full_img": False,
            "tile_iou_threshold": Tiling.model_fields["tile_iou_threshold"].default,
        }
        configuration = {key: value for key, value in legacy_defaults.items() if key not in model_info}
        tiler = tiler_cls(model, configuration, execution_mode="async")
        logger.info("Model is tiled, running it with {}", type(tiler).__name__)
        return tiler

    @staticmethod
    def unload(handle: LoadedModelHandle) -> None:
        """
        Release all native OpenVINO resources held by the model.

        Explicitly deletes the compiled model and async queue from the adapter so that OpenVINO frees GPU/CPU memory
        immediately rather than waiting for the Python GC.

        Before deleting the async inference queue, all in-flight requests are drained via ``wait_all()``.
        This is essential: the ``AsyncInferQueue`` destructor waits for outstanding requests to finish **while
        holding the GIL**, but an outstanding request can only finish by running its Python completion callback,
        which itself needs the GIL. Deleting the queue with a request still in flight therefore deadlocks the
        whole inference process (it wedges inside ``del``, never loading another model again - observed as a frozen
        / black video stream after toggling the pipeline). ``wait_all()`` releases the GIL while waiting, allowing
        the pending callbacks to run and complete, so the subsequent ``del`` has nothing left to wait for.

        Args:
            handle: The handle returned by a previous call to `load`.
        """
        from model_api.adapters import OpenvinoAdapter

        logger.info("Unloading model '{}'", handle.model_id)
        adapter = cast(OpenvinoAdapter, handle.model.inference_adapter)
        if hasattr(adapter, "async_queue"):
            # Drain in-flight requests with the GIL released to avoid a GIL deadlock in the queue destructor.
            try:
                adapter.async_queue.wait_all()
            except Exception:
                logger.exception("Error while draining in-flight inference requests during unload")
            del adapter.async_queue
        if hasattr(adapter, "compiled_model"):
            del adapter.compiled_model
