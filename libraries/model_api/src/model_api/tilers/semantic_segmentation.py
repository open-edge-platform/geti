#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#

from __future__ import annotations

from contextlib import contextmanager

import numpy as np

from model_api.models import ImageResultWithSoftPrediction, SegmentationModel

from .tiler import Tiler


class SemanticSegmentationTiler(Tiler[ImageResultWithSoftPrediction]):
    """Tiler for segmentation models."""

    def _postprocess_tile(
        self,
        predictions: ImageResultWithSoftPrediction,
        coord: list[int],
    ) -> dict:
        """Converts predictions to a format convenient for further merging.

        Args:
            predictions (ImageResultWithSoftPrediction): predictions from SegmentationModel
            coord (list[int]): coordinates of the tile

        Returns:
            dict: postprocessed predictions
        """
        output_dict = {}
        output_dict["coord"] = coord
        output_dict["masks"] = predictions.soft_prediction
        return output_dict

    def _merge_results(
        self,
        results: list[dict],
        shape: tuple[int, int, int],
    ) -> ImageResultWithSoftPrediction:
        """Merge the results from all tiles.

        Args:
            results (list[dict]): list of tile predictions
            shape (tuple[int, int, int]): shape of the original image

        Returns:
            ImageResultWithSoftPrediction: merged predictions
        """
        height, width = shape[:2]
        num_classes = len(self.model.params.labels)
        full_logits_mask = np.zeros((height, width, num_classes), dtype=np.float32)
        vote_mask = np.zeros((height, width), dtype=np.int32)
        for result in results:
            x1, y1, x2, y2 = result["coord"]
            mask = result["masks"]
            vote_mask[y1:y2, x1:x2] += 1
            full_logits_mask[y1:y2, x1:x2, :] += mask[: y2 - y1, : x2 - x1, :]

        # All classes share the same vote count. Choose the winner before rounding
        # the mean to float32, then reuse the accumulator instead of allocating float64.
        index_mask = full_logits_mask.argmax(2)
        votes = vote_mask[:, :, None]
        # Pixels outside the supplied tiles retain their initial zero scores.
        np.divide(full_logits_mask, votes, out=full_logits_mask, where=votes > 0)
        return ImageResultWithSoftPrediction(
            resultImage=index_mask,
            soft_prediction=full_logits_mask,
            feature_vector=np.array([]),
            saliency_map=np.array([]),
        )

    @contextmanager
    def _setup_model(self):
        """Enable soft predictions on the underlying model while tiling.

        Overlapping tiles are merged by accumulating per-class soft logits
        (:meth:`_merge_results`), so the underlying segmentation model must return
        soft predictions for both the full-image (:meth:`__call__`) and pre-tiled
        (:meth:`predict_tiles`) inference paths.
        """
        return_soft_prediction_state = None
        if isinstance(self.model, SegmentationModel):
            return_soft_prediction_state = self.model.params.return_soft_prediction
            self.model._return_soft_prediction = True  # noqa: SLF001
        try:
            yield
        finally:
            if isinstance(self.model, SegmentationModel):
                self.model._return_soft_prediction = return_soft_prediction_state  # noqa: SLF001
