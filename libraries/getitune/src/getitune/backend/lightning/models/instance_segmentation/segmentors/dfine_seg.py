# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""D-FINE-seg S network, adapted from https://github.com/ArgoHA/D-FINE-seg."""

from __future__ import annotations

from typing import Any

import torch
from torch import Tensor, nn
from torch.nn import functional as f

from getitune.backend.lightning.models.common.layers.transformer_layers import MLP
from getitune.backend.lightning.models.detection.backbones.hgnetv2 import HGNetv2
from getitune.backend.lightning.models.detection.heads.dfine_decoder import DFINETransformer, DFINETransformerModule
from getitune.backend.lightning.models.detection.necks.dfine_hybrid_encoder import HybridEncoder
from getitune.backend.lightning.models.instance_segmentation.losses.dfine_seg_loss import DFineSegCriterion


class MaskDecoder(nn.Module):
    """Fuse stride-8, stride-16 and stride-32 encoder features into stride-4 mask features."""

    def __init__(self, in_channels: list[int], mask_dim: int) -> None:
        super().__init__()
        self.lateral = nn.ModuleList(nn.Conv2d(ch, mask_dim, 1, bias=False) for ch in in_channels)
        self.bn = nn.ModuleList(nn.GroupNorm(32, mask_dim) for _ in in_channels)
        self.fusion_conv = nn.Conv2d(mask_dim, mask_dim, 3, padding=1, bias=False)
        self.fusion_norm = nn.GroupNorm(32, mask_dim)
        self.up_conv = nn.Conv2d(mask_dim, mask_dim, 3, padding=1, bias=False)
        self.bn1 = nn.GroupNorm(32, mask_dim)
        nn.init.kaiming_normal_(self.up_conv.weight, mode="fan_out", nonlinearity="relu")

    def forward(self, features: list[Tensor]) -> Tensor:
        """Return mask features shared by every query and decoder layer."""
        fused = self.bn[0](self.lateral[0](features[0]))
        for i in range(1, len(features)):
            level = self.bn[i](self.lateral[i](features[i]))
            fused = fused + f.interpolate(level, size=fused.shape[-2:], mode="bilinear", align_corners=False)
        fused = self.fusion_norm(self.fusion_conv(fused)).relu()
        fused = f.interpolate(fused, scale_factor=2.0, mode="bilinear", align_corners=False)
        return self.bn1(self.up_conv(fused)).relu()


class DFineSegDecoder(DFINETransformerModule):
    """Add a mask to each D-FINE S query, including auxiliary and denoising queries."""

    def __init__(self, num_classes: int, input_size: tuple[int, int]) -> None:
        config = DFINETransformer.decoder_cfg["dfine_hgnetv2_s"]
        super().__init__(num_classes=num_classes, eval_spatial_size=input_size, **config)
        num_candidates = self.get_buffer("anchors").shape[1]
        if num_candidates < self.num_queries:
            msg = f"Input size {input_size} provides {num_candidates} candidates for {self.num_queries} queries."
            raise ValueError(msg)
        self.register_load_state_dict_pre_hook(self._keep_input_grid)
        mask_dim = 256
        self.mask_decoder = MaskDecoder(config["feat_channels"], mask_dim)
        self.mask_head = MLP(self.hidden_dim, self.hidden_dim, mask_dim, num_layers=3, activation=nn.ReLU)
        self.mask_scale = mask_dim**-0.5

    @staticmethod
    def _keep_input_grid(module: nn.Module, state_dict: dict[str, Tensor], prefix: str, *_args: object) -> None:
        # These buffers depend only on the configured image shape. A checkpoint may use another aspect ratio.
        for name in ("anchors", "valid_mask"):
            state_dict[prefix + name] = module.get_buffer(name)

    def forward(
        self,
        feats: list[Tensor],
        targets: list[dict[str, Tensor]] | None = None,
        explain_mode: bool = False,
        *,
        query_states: list[Tensor] | None = None,
    ) -> dict[str, Any]:
        """Return mask logits during training and mask probabilities during inference."""
        queries: list[Tensor] = []
        outputs = super().forward(feats, targets, explain_mode, query_states=queries)
        if query_states is not None:
            query_states.extend(queries)
        pixels = self.mask_decoder(feats)
        layers = [*outputs.get("aux_outputs", []), outputs]
        for i, (query, layer) in enumerate(zip(queries, layers, strict=True)):
            logits = torch.einsum("bqc,bchw->bqhw", self.mask_head(query) * self.mask_scale, pixels)
            if "dn_meta" in outputs:
                denoising, logits = logits.split(outputs["dn_meta"]["dn_num_split"], dim=1)
                outputs["dn_outputs"][i]["pred_masks"] = denoising
            layer["pred_masks"] = logits if self.training else logits.sigmoid()
        return outputs


class DFineSegS(nn.Module):
    """D-FINE-seg S with a shared HGNetv2 backbone for boxes, classes and instance masks."""

    def __init__(self, num_classes: int, input_size: tuple[int, int] = (640, 640)) -> None:
        super().__init__()
        model_name = "dfine_hgnetv2_s"
        self.backbone = HGNetv2(model_name)
        self.encoder = HybridEncoder(model_name, eval_spatial_size=input_size)
        self.decoder = DFineSegDecoder(num_classes, input_size)
        self.criterion = DFineSegCriterion(num_classes)

    def forward(
        self,
        images: Tensor,
        targets: list[dict[str, Tensor]] | None = None,
        *,
        return_loss: bool = False,
    ) -> dict[str, Any]:
        """Return raw query predictions or the training losses for the supplied targets."""
        outputs = self.decoder(self.encoder(self.backbone(images)), targets)
        if return_loss:
            if targets is None:
                msg = "Targets are required to compute D-FINE-seg training losses."
                raise ValueError(msg)
            return self.criterion(outputs, targets)
        return outputs
