# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Shared Pydantic configuration models for getitrack.

`TrackerConfig` holds the parameters common to every algorithm. Each algorithm
defines its own subclass (e.g. `ByteTrackConfig`) and registers it under an
``algorithm`` name; loading dispatches on that name so a config validates against
the matching algorithm and rejects parameters that do not apply.

Sub-configs (lifecycle, motion, interpolation) group related fields. Field
docstrings become schema ``description`` strings via ``use_attribute_docstrings``.
"""

from __future__ import annotations

import warnings
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class AlgorithmType(StrEnum):
    """Identifier resolving to a registered `BaseTracker` subclass."""

    BYTETRACK = "bytetrack"
    SPARSETRACK = "sparsetrack"
    SORT = "sort"
    IOU = "iou"
    OCSORT = "ocsort"
    BOTSORT = "botsort"
    MEMORY = "memory"


class InterpolationMethod(StrEnum):
    """Strategy used by the post-processing interpolator."""

    LINEAR = "linear"
    KALMAN = "kalman"
    SPLINE = "spline"


class DistanceMetric(StrEnum):
    """Pairwise bbox distance used for detection-to-track association.

    - ``IOU``: the reference ``1 - IoU`` cost.
    - ``GIOU``: adds an enclosing-box penalty.
    - ``DIOU``: adds a centre-distance term.
    - ``CIOU``: extends DIoU with an aspect-ratio term.
    """

    IOU = "iou"
    GIOU = "giou"
    DIOU = "diou"
    CIOU = "ciou"


class ReIDBackend(StrEnum):
    """Inference backend used to run the appearance (ReID) model.

    ``torch`` runs the torchreid model natively; ``openvino`` runs an OpenVINO IR,
    either supplied directly or auto-exported from the torchreid model and cached.
    """

    OPENVINO = "openvino"
    TORCH = "torch"


class GMCMethod(StrEnum):
    """Algorithm used to estimate frame-to-frame camera motion (GMC)."""

    SPARSE_OPT_FLOW = "sparse_opt_flow"
    ECC = "ecc"
    ORB = "orb"
    SIFT = "sift"


class _StrictModel(BaseModel):
    """Base for config models: reject unknown keys and expose field docstrings."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class LifecycleConfig(_StrictModel):
    """Track creation, confirmation, and removal parameters."""

    max_age: Annotated[int, Field(ge=1)] = 30
    """Consecutive missed frames a LOST track may accumulate before removal."""

    min_hits: Annotated[int, Field(ge=1)] = 2
    """Observed detections required to promote a TENTATIVE track to ACTIVE.
    Trackers may bypass this on the first frame of a sequence."""

    tentative_max_age: Annotated[int, Field(ge=0)] = 0
    """Consecutive missed frames a TENTATIVE track tolerates before removal.
    0 removes on the first miss."""


class MotionConfig(_StrictModel):
    """Kalman filter and motion model parameters."""

    process_noise: Annotated[float, Field(gt=0.0)] = 1.0
    """Multiplier on the process-noise covariance (Q). Larger values weight observations over the motion prior."""

    measurement_noise: Annotated[float, Field(gt=0.0)] = 1.0
    """Multiplier on the measurement-noise covariance (R). Larger values weight the motion prior over observations."""

    velocity_decay: Annotated[float, Field(gt=0.0, le=1.0)] = 1.0
    """Per-frame velocity damping in ``(0, 1]``. The default 1.0 matches the
    reference (no damping); values below 1.0 simulate gradual deceleration."""


class InterpolationConfig(_StrictModel):
    """Bbox interpolation and smoothing parameters."""

    enabled: bool = True
    """Enable the interpolation post-processing stage."""

    method: InterpolationMethod = InterpolationMethod.LINEAR
    """Interpolation strategy used when ``enabled`` is true."""

    max_gap: Annotated[int, Field(ge=1)] = 5
    """Maximum consecutive missing frames bridged by interpolation."""

    smoothing_window: Annotated[int, Field(ge=1)] = 5
    """Samples in the centred moving average applied to interpolated boxes. Must
    be odd; 1 disables smoothing."""

    online: bool = False
    """Run causally: bridge a gap only once its closing observation is within
    ``online_buffer`` frames of lookahead. False bridges every gap offline."""

    online_buffer: Annotated[int, Field(ge=0)] = 0
    """Frames of lookahead permitted in online mode. 0 is strictly causal (zero latency)."""

    @model_validator(mode="after")
    def _smoothing_window_is_odd(self) -> InterpolationConfig:
        """Reject an even smoothing window: a centred average has no centre and would average one extra sample."""
        if self.smoothing_window % 2 == 0:
            msg = f"smoothing_window must be odd for a centred average; got {self.smoothing_window}"
            raise ValueError(msg)
        return self


class ReIDConfig(_StrictModel):
    """Appearance-model (ReID) parameters shared by appearance-aware trackers.

    A ReID model is sourced either from torchreid (set ``model_name``) or as a
    prebuilt OpenVINO IR (set ``model_path`` to a ``.xml`` with ``backend`` left
    at ``openvino``). With ``model_name`` set, ``backend`` selects how it runs:
    ``torch`` natively, or ``openvino`` via an IR auto-exported and cached from
    the torchreid model.
    """

    enabled: bool = False
    """Enable appearance embedding via a ReID model. When false, callers may
    still supply ``Detections.embeddings`` directly."""

    backend: ReIDBackend = ReIDBackend.OPENVINO
    """Inference backend for the ReID model (``openvino`` or ``torch``)."""

    model_name: str | None = None
    """torchreid architecture name (e.g. ``osnet_x1_0``). When set, the model is
    built with torchreid; the ``torch`` backend runs it natively and the
    ``openvino`` backend auto-exports it to a cached IR."""

    model_path: Path | None = None
    """Model weights location. With ``model_name`` set, an optional torchreid
    ``.pth.tar`` checkpoint (torchreid downloads ImageNet-pretrained weights when
    omitted). Without ``model_name``, a prebuilt OpenVINO IR ``.xml`` to run
    directly."""

    device: str = "CPU"
    """Device the model runs on. OpenVINO device string (e.g. ``CPU``, ``GPU``)
    for the OpenVINO backend; mapped to ``cpu``/``cuda`` for the torch backend."""

    input_size: tuple[Annotated[int, Field(gt=0)], Annotated[int, Field(gt=0)]] = (256, 128)
    """ReID model input ``(height, width)`` in pixels (OSNet default 256x128)."""

    cache_dir: Path | None = None
    """Directory for IRs auto-exported from a torchreid model on the openvino
    backend. Defaults to ``~/.cache/getitrack/reid`` when omitted."""

    @model_validator(mode="after")
    def _warn_enabled_without_model(self) -> ReIDConfig:
        """Warn when ReID is enabled but no model source is configured."""
        if self.enabled and self.model_name is None and self.model_path is None:
            warnings.warn(
                "ReIDConfig.enabled is True but neither model_name nor model_path "
                "is set; no ReID model will be built. Supply Detections.embeddings "
                "directly, or set model_name (torchreid) or model_path (IR) to "
                "embed detections automatically.",
                UserWarning,
                stacklevel=2,
            )
        return self


class GMCConfig(_StrictModel):
    """Global motion compensation (camera-motion) parameters.

    When enabled, an appearance-aware tracker estimates the affine camera motion
    between consecutive frames and warps its predicted track states by it before
    association (BoT-SORT's GMC).
    """

    enabled: bool = False
    """Enable camera-motion compensation. The caller must feed frames to the
    tracker's estimator (e.g. ``tracker.apply_camera_motion(frame)``) each frame."""

    method: GMCMethod = GMCMethod.SPARSE_OPT_FLOW
    """Motion-estimation algorithm (BoT-SORT defaults to sparse optical flow)."""

    downscale: Annotated[int, Field(ge=1)] = 2
    """Integer factor the frame is downscaled by before estimation. 1 disables
    downscaling."""


class TrackerConfig(_StrictModel):
    """Parameters shared by all tracking algorithms.

    Each algorithm subclasses this with its own parameters and pins
    ``algorithm`` to a single value. Load any variant from YAML via
    `TrackerConfig.from_yaml`, which dispatches on the ``algorithm`` key.
    """

    algorithm: AlgorithmType
    """Algorithm identifier; each subclass defaults it to a single value."""

    verbose: bool = False
    """Log a one-line tracking summary per frame at INFO level on the ``getitrack`` logger."""

    class_filter: list[int] | None = None
    """Track only detections whose class id is in this list; None tracks all
    classes. Applied before association, so excluded classes never spawn or
    match tracks."""

    score_threshold: Annotated[float, Field(ge=0.0, le=1.0)] = 0.1
    """Low-score floor for tracking; detections scoring at or below this are excluded."""

    distance_metric: DistanceMetric = DistanceMetric.IOU
    """Pairwise bbox distance used for association. ``iou`` is the reference
    ``1 - IoU`` cost; ``giou``/``diou``/``ciou`` extend it and stay informative
    for weakly overlapping or disjoint boxes. Cost limits are calibrated for the
    ``[0, 1]`` IoU range, so retune thresholds when selecting a wider-range metric."""

    lifecycle: LifecycleConfig = Field(default_factory=LifecycleConfig)
    """Track creation, confirmation, and removal parameters."""

    motion: MotionConfig = Field(default_factory=MotionConfig)
    """Kalman filter and motion model parameters."""

    interpolation: InterpolationConfig = Field(default_factory=InterpolationConfig)
    """Bbox interpolation and smoothing parameters."""

    @model_validator(mode="after")
    def _algorithm_matches_variant(self) -> TrackerConfig:
        """Reject an ``algorithm`` value that differs from the one a subclass pins."""
        field = type(self).model_fields["algorithm"]
        if not field.is_required() and self.algorithm != field.default:
            msg = f"{type(self).__name__} pins algorithm={field.default!r}; got {self.algorithm!r}"
            raise ValueError(msg)
        return self

    @classmethod
    def from_yaml(cls, path: str | Path) -> TrackerConfig:
        """Load and validate a tracker configuration from a YAML file.

        Dispatches on the ``algorithm`` key (default ``bytetrack``) and returns
        the matching algorithm's config variant.
        """
        from getitrack.core.registry import resolve_tracker_config

        with Path(path).open(encoding="utf-8") as f:
            raw: Any = yaml.safe_load(f)
        return resolve_tracker_config(raw or {})

    def to_yaml(self, path: str | Path) -> None:
        """Serialise this configuration to a YAML file."""
        with Path(path).open("w", encoding="utf-8") as f:
            yaml.safe_dump(self.model_dump(mode="json"), f, default_flow_style=False, sort_keys=False)
