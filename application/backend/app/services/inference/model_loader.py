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

if TYPE_CHECKING:
    import numpy as np
    from model_api.adapters import OpenvinoAdapter
    from model_api.models import Model
    from model_api.models.result import Result
    from model_api.tilers import Tiler

MODELAPI_NSTREAMS = os.getenv("MODELAPI_NSTREAMS", "2")


@dataclass(frozen=True)
class LoadedModelHandle:
    """Holds a loaded Model API model together with the identifiers used to load it."""

    model_id: UUID
    variant_id: UUID
    device: DeviceInfo
    model: "Model"
    loaded_at: datetime
    tiler: "Tiler | None" = None

    @property
    def is_tiled(self) -> bool:
        """Whether inference for this model runs through a Model API tiler."""
        return self.tiler is not None

    def infer_batch(self, inputs: list["np.ndarray"]) -> list["Result"]:
        """Run inference on a batch of images, applying tiling when configured."""
        if self.tiler is not None:
            return [self.tiler(image) for image in inputs]
        return self.model.infer_batch(inputs)


class ModelLoader:
    """
    Responsible for loading and unloading OpenVINO models via Model API.

    This is a low-level utility shared by higher-level services (e.g. ActiveModelService, InferenceServer).
    It owns the lifecycle of the native OpenVINO objects and ensures they are properly released on unload.
    """

    @staticmethod
    def _create_tiler(model: "Model", adapter: "OpenvinoAdapter") -> "Tiler | None":
        """Wrap ``model`` in the matching Model API tiler when ``tile_size`` metadata is embedded in the IR."""
        from model_api.models import DetectionModel, InstanceSegmentationModel, SegmentationModel
        from model_api.tilers import DetectionTiler, InstanceSegmentationTiler, SemanticSegmentationTiler

        try:
            model_info = adapter.get_rt_info(["model_info"]).astype(dict)
        except RuntimeError:
            return None

        if not isinstance(model_info, dict) or "tile_size" not in model_info:
            return None

        task_type = model_info.get("task_type")
        tiler_cls: type[Tiler] | None = None
        if task_type == "detection":
            tiler_cls = DetectionTiler
        elif task_type == "instance_segmentation":
            tiler_cls = InstanceSegmentationTiler
        elif task_type == "segmentation":
            tiler_cls = SemanticSegmentationTiler
        elif isinstance(model, InstanceSegmentationModel):
            tiler_cls = InstanceSegmentationTiler
        elif isinstance(model, DetectionModel):
            tiler_cls = DetectionTiler
        elif isinstance(model, SegmentationModel):
            tiler_cls = SemanticSegmentationTiler

        if tiler_cls is None:
            logger.warning(
                "Model has tile_size metadata but unsupported task_type '{}' ({}); running untiled",
                task_type,
                type(model).__name__,
            )
            return None

        # getitune trains and evaluates tiled models without a full-image pass, whereas Model API's
        # Tiler defaults tile_with_full_img=True. Disable it unless the IR explicitly specifies it.
        config: dict[str, object] = {} if "tile_with_full_img" in model_info else {"tile_with_full_img": False}
        tiler = tiler_cls(model, configuration=config, execution_mode="async")
        logger.info(
            "Enabled {} (tile_size={}, tiles_overlap={}, tile_with_full_img={})",
            type(tiler).__name__,
            getattr(tiler, "tile_size", None),
            getattr(tiler, "tiles_overlap", None),
            getattr(tiler, "tile_with_full_img", None),
        )
        return tiler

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
        tiler = ModelLoader._create_tiler(model, adapter)
        return LoadedModelHandle(
            model_id=model_id,
            variant_id=variant_id,
            device=device,
            model=model,
            loaded_at=datetime.now(),
            tiler=tiler,
        )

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
