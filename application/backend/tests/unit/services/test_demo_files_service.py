# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from importlib import resources
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import numpy as np
import pytest
from PIL import Image as PILImage

from app.models import MediaStorage
from app.models.media import ImageFormat, MediaType, OmeImage
from app.models.model_manifest import License
from app.models.model_revision import ModelFormat
from app.models.ome import (
    GrayscaleProjection,
    OmeChannelInfo,
    OmeImageMetadata,
    OmeIntensityWindow,
    OmePyramidLevel,
    RgbChannelAssignment,
    RgbProjection,
)
from app.services.demo_files_service import _LICENSE_FILES_BY_NAME, DemoFilesService, load_license_files
from app.services.model_manifest_service import ModelManifestService
from app.supported_models.attributions import ModelAttribution, get_model_attribution

# Licenses which explicitly allow to satisfy their terms with a link to the license text
# (e.g. CC BY-NC 4.0, Section 3(a)(1)(C)), so no copy is bundled with the exported model.
_LINK_ONLY_LICENSES = {"CC BY-NC 4.0", "CC BY-NC-SA 4.0"}


def _all_used_license_names() -> set[str]:
    """Names of all the licenses used by the static model manifests and by the timm catalog."""
    names = {manifest.license.name for manifest in ModelManifestService.get_model_manifests().values()}
    snapshot = json.loads(
        resources.files("app.supported_models").joinpath("timm_catalog_snapshot.json").read_text(encoding="utf-8")
    )
    names.update(entry["license"] for entry in snapshot["backbones"])
    return names


@pytest.fixture
def fxt_demo_files_service() -> DemoFilesService:
    # A media service without any media: the bundle is built without a sample image.
    media_service = MagicMock()
    media_service.list_media.return_value = []
    return DemoFilesService(media_service=media_service)


class TestDemoFilesServiceLicensing:
    @pytest.mark.parametrize(
        "license_name, expected_files",
        [
            ("AGPL-3.0", {"LICENSE": "GNU AFFERO GENERAL PUBLIC LICENSE"}),
            ("Apache 2.0", {"LICENSE": "Apache License"}),
            ("Apple ML MobileOne License", {"LICENSE": "ML-MobileOne"}),
            ("Apple-AMLR", {"LICENSE": "Apple Machine Learning Research Model"}),
            ("Apple-ASCL", {"LICENSE": "This Apple software is supplied to you by Apple"}),
            ("BSD-3-Clause", {"LICENSE": "Redistribution and use in source and binary forms"}),
            ("DEIMv2 License", {"LICENSE": "# DEIMv2 License"}),
            ("DINOv3 License", {"LICENSE": "# DINOv3 License"}),
            ("EdgeCrafter", {"LICENSE": "# EdgeCrafter License"}),
            ("Fair Noncommercial Research License", {"LICENSE": "# FAIR Noncommercial Research License"}),
            (
                "GEMMA",
                {
                    "LICENSE": "# Gemma Terms of Use",
                    "NOTICE": "Gemma is provided under and subject to the Gemma Terms of Use found at "
                    "ai.google.dev/gemma/terms",
                },
            ),
            ("MIT", {"LICENSE": "MIT License"}),
            (
                "NVIDIA Open Model License",
                {
                    "LICENSE": "# NVIDIA Open Model License Agreement",
                    "NOTICE": "Licensed by NVIDIA Corporation under the NVIDIA Open Model License",
                },
            ),
            ("Qwen Community License 1.0", {"LICENSE": "Qwen Community License 1.0"}),
            ("SAPIENS2 License", {"LICENSE": "# Sapiens2 License"}),
            ("CC BY-NC 4.0", {}),
            ("CC BY-NC-SA 4.0", {}),
        ],
    )
    @pytest.mark.parametrize("model_format", [ModelFormat.OPENVINO, ModelFormat.ONNX])
    def test_license_referenced_and_bundled_when_required(
        self,
        fxt_demo_files_service: DemoFilesService,
        model_format: ModelFormat,
        license_name: str,
        expected_files: dict[str, str],
    ) -> None:
        license_url = "https://example.com/license"

        files = fxt_demo_files_service.build_demo_files(
            project_id=uuid4(), model_format=model_format, license=License(name=license_name, url=license_url)
        )

        by_name = {f.name: f.data for f in files}
        readme = by_name["README.md"].decode("utf-8")

        # The README always references the license by name and URL.
        assert "## Licensing" in readme
        assert (
            f'This model is distributed under the "{license_name}" license, '
            f"the full text is available [here]({license_url})." in readme
        )

        # Only the required license files are bundled, with the expected content.
        bundled_license_files = {name for name in by_name if name in ("LICENSE", "NOTICE")}
        assert bundled_license_files == set(expected_files)
        for filename, snippet in expected_files.items():
            assert snippet in by_name[filename].decode("utf-8")

        if not expected_files:
            assert "A copy of the license is included" not in readme
        elif len(expected_files) == 1:
            assert "A copy of the license is included in the `LICENSE` file of this archive." in readme
        else:
            assert "A copy of the license is included in the `LICENSE` and `NOTICE` files of this archive." in readme

    def test_no_license_section_without_license(self, fxt_demo_files_service: DemoFilesService) -> None:
        files = fxt_demo_files_service.build_demo_files(project_id=uuid4(), model_format=ModelFormat.OPENVINO)

        by_name = {f.name: f.data for f in files}
        assert "LICENSE" not in by_name
        assert "## Licensing" not in by_name["README.md"].decode("utf-8")

    def test_no_files_for_non_deployable_format(self, fxt_demo_files_service: DemoFilesService) -> None:
        files = fxt_demo_files_service.build_demo_files(
            project_id=uuid4(),
            model_format=ModelFormat.PYTORCH,
            license=License(name="AGPL-3.0", url="https://www.ultralytics.com/legal/agpl-3-0-software-license"),
        )

        assert files == []


class TestLicenseFiles:
    def test_vv_field_v04_notice_is_bundled(self) -> None:
        attribution = get_model_attribution("object-detection-vv-field-v04")
        assert attribution is not None
        files = load_license_files("Apache 2.0", attribution)
        assert b"Apache License" in files["LICENSE"]
        assert b"Yura Volokitin" in files["NOTICE"]

    @pytest.mark.parametrize("license_name", sorted(_LICENSE_FILES_BY_NAME))
    def test_license_file_resources_exist(self, license_name: str) -> None:
        license_files = load_license_files(license_name)

        assert "LICENSE" in license_files
        for data in license_files.values():
            assert len(data.strip()) > 0

    def test_unknown_license_has_no_files(self) -> None:
        assert load_license_files("Some Unknown License") == {}

    def test_bundled_license_names_are_used(self) -> None:
        """Guard against a license being renamed in the manifests or in the timm catalog, which would
        silently stop bundling its text with exported models."""
        unused = set(_LICENSE_FILES_BY_NAME) - _all_used_license_names()

        assert not unused, f"License files not referenced by any model manifest: {sorted(unused)}"

    def test_all_used_licenses_are_handled(self) -> None:
        """Every license used by a model must either have its files bundled or be explicitly link-only.

        When adding a model with a new license, check whether its terms require a copy of the license
        (or other notices) to be redistributed with the model, and update `_LICENSE_FILES_BY_NAME` in
        `app/services/demo_files_service.py` or `_LINK_ONLY_LICENSES` in this test accordingly.
        """
        unhandled = _all_used_license_names() - set(_LICENSE_FILES_BY_NAME) - _LINK_ONLY_LICENSES

        assert not unhandled, f"Licenses without redistribution policy: {sorted(unhandled)}"


_MIT_ATTRIBUTION = ModelAttribution(
    name="Foo Net",
    models=("image-classification-timm-foo_*",),
    creators="Foo Research Lab",
    copyright="Copyright (c) 2021 Foo Research Lab\nCopyright (c) Bar Inc.",
    source="https://github.com/foo/foo-net",
)


class TestDemoFilesServiceAttribution:
    @pytest.mark.parametrize("license_name", ["MIT", "BSD-3-Clause"])
    def test_upstream_copyright_notice_in_license_file(
        self, fxt_demo_files_service: DemoFilesService, license_name: str
    ) -> None:
        """MIT and BSD-3-Clause require the original copyright notice to be retained in copies."""
        files = fxt_demo_files_service.build_demo_files(
            project_id=uuid4(),
            model_format=ModelFormat.OPENVINO,
            license=License(name=license_name, url="https://example.com/license"),
            attribution=_MIT_ATTRIBUTION,
        )

        license_text = {f.name: f.data for f in files}["LICENSE"].decode("utf-8")
        assert "Copyright (c) 2021 Foo Research Lab\nCopyright (c) Bar Inc." in license_text
        assert "<copyright notice>" not in license_text

    @pytest.mark.parametrize(
        "license_name, expect_license_file",
        [("MIT", True), ("BSD-3-Clause", True), ("CC BY-NC 4.0", False), ("CC BY-NC-SA 4.0", False)],
    )
    @pytest.mark.parametrize(
        "model_format, format_name", [(ModelFormat.OPENVINO, "OpenVINO IR"), (ModelFormat.ONNX, "ONNX")]
    )
    def test_attribution_and_modifications_in_readme(
        self,
        fxt_demo_files_service: DemoFilesService,
        license_name: str,
        expect_license_file: bool,
        model_format: ModelFormat,
        format_name: str,
    ) -> None:
        license_url = "https://example.com/license"

        files = fxt_demo_files_service.build_demo_files(
            project_id=uuid4(),
            model_format=model_format,
            license=License(name=license_name, url=license_url),
            attribution=_MIT_ATTRIBUTION,
        )

        by_name = {f.name: f.data for f in files}
        readme = by_name["README.md"].decode("utf-8")
        assert ("LICENSE" in by_name) is expect_license_file
        # Link to the license text
        assert f"[here]({license_url})" in readme
        # Identification of the creators, source and copyright notice of the original work
        assert "### Attribution" in readme
        assert (
            'This model is derived from the pretrained model "Foo Net", created by Foo Research Lab, '
            "available at <https://github.com/foo/foo-net>." in readme
        )
        assert "```text\nCopyright (c) 2021 Foo Research Lab\nCopyright (c) Bar Inc.\n```" in readme
        # Indication of the modifications and reference to the disclaimer of warranties
        assert "### Modifications" in readme
        assert f"fine-tuned with Geti on a custom dataset and exported to the {format_name} format" in readme
        assert "disclaimer of warranties" in readme

    def test_attribution_without_copyright_notice(self, fxt_demo_files_service: DemoFilesService) -> None:
        attribution = _MIT_ATTRIBUTION.model_copy(update={"copyright": None})

        files = fxt_demo_files_service.build_demo_files(
            project_id=uuid4(),
            model_format=ModelFormat.OPENVINO,
            license=License(name="MIT", url="https://example.com/license"),
            attribution=attribution,
        )

        by_name = {f.name: f.data for f in files}
        assert "Copyright (c) Foo Research Lab" in by_name["LICENSE"].decode("utf-8")
        assert "The original work does not provide a copyright notice." in by_name["README.md"].decode("utf-8")

    def test_missing_attribution_falls_back_to_generic_notice(self, fxt_demo_files_service: DemoFilesService) -> None:
        files = fxt_demo_files_service.build_demo_files(
            project_id=uuid4(),
            model_format=ModelFormat.OPENVINO,
            license=License(name="MIT", url="https://example.com/license"),
        )

        by_name = {f.name: f.data for f in files}
        license_text = by_name["LICENSE"].decode("utf-8")
        readme = by_name["README.md"].decode("utf-8")
        assert "Copyright (c) the authors of the original model and its pretrained weights" in license_text
        assert "<copyright notice>" not in license_text
        assert "### Attribution" not in readme
        assert "### Modifications" in readme

    @pytest.mark.parametrize("license_name", sorted(_LICENSE_FILES_BY_NAME))
    def test_no_placeholder_left_in_license_files(self, license_name: str) -> None:
        for data in load_license_files(license_name, attribution=_MIT_ATTRIBUTION).values():
            assert b"<copyright notice>" not in data


class TestDemoFilesServiceOmeFallback:
    @pytest.mark.parametrize(
        "size_x, size_y, pyramid_levels, expected_level, expected_output_size, expected_dims",
        [
            (
                40000,
                30000,
                [
                    OmePyramidLevel(level=0, width=40000, height=30000),
                    OmePyramidLevel(level=1, width=10000, height=7500),
                    OmePyramidLevel(level=2, width=2500, height=1875),
                ],
                2,
                None,
                (2500, 1875),
            ),
            (
                40000,
                20000,
                [
                    OmePyramidLevel(level=0, width=40000, height=20000),
                    OmePyramidLevel(level=1, width=8192, height=4096),
                ],
                1,
                (4096, 2048),
                (4096, 2048),
            ),
            (
                12000,
                6000,
                [],
                0,
                (4096, 2048),
                (4096, 2048),
            ),
        ],
        ids=["fits_pyramid_level", "downsamples_coarsest_pyramid_level", "downsamples_non_pyramidal"],
    )
    def test_select_ome_demo_level(
        self,
        size_x: int,
        size_y: int,
        pyramid_levels: list[OmePyramidLevel],
        expected_level: int,
        expected_output_size: tuple[int, int] | None,
        expected_dims: tuple[int, int],
    ) -> None:
        info = OmeImageMetadata(
            size_x=size_x,
            size_y=size_y,
            size_z=5,
            size_c=3,
            size_t=3,
            dimension_order="XYCZT",
            pixel_type="uint8",
            pyramid_levels=pyramid_levels,
            channel_projection=RgbProjection(
                channels=(
                    RgbChannelAssignment(channel=0, target="red"),
                    RgbChannelAssignment(channel=1, target="green"),
                    RgbChannelAssignment(channel=2, target="blue"),
                )
            ),
        )

        level, output_size, target_dims = DemoFilesService._select_ome_demo_level(info)

        assert level == expected_level
        assert output_size == expected_output_size
        assert target_dims == expected_dims

    def test_oversized_ome_plane_uses_bounded_pyramid_fallback(self, tmp_path: Path) -> None:
        project_id = uuid4()
        media_id = uuid4()
        dummy_file = tmp_path / f"{media_id}.ome.tiff"
        dummy_file.write_bytes(b"placeholder")

        ome_image = OmeImage(
            id=media_id,
            project_id=project_id,
            type=MediaType.OME_IMAGE,
            name="huge_slide",
            format=ImageFormat.OME_TIFF,
            width=40000,
            height=30000,
            size=1024,
            source_id=None,
            size_z=5,
            size_c=1,
            size_t=3,
        )
        info = OmeImageMetadata(
            size_x=40000,
            size_y=30000,
            size_z=5,
            size_c=1,
            size_t=3,
            dimension_order="XYCZT",
            pixel_type="uint8",
            channels=[OmeChannelInfo(index=0, window=OmeIntensityWindow(min=0, max=255))],
            pyramid_levels=[
                OmePyramidLevel(level=0, width=40000, height=30000),
                OmePyramidLevel(level=1, width=32, height=24),
            ],
            channel_projection=GrayscaleProjection(channel=0),
        )

        media_service = MagicMock()
        media_service.ome_max_segment_bytes = None
        media_service.list_media.side_effect = [[], [], [ome_image]]
        media_service.get_ome_image_info.return_value = info
        media_service.get_media_storage.return_value = MediaStorage(root=dummy_file)

        fake_handle = MagicMock()
        fake_handle.__enter__.return_value = fake_handle
        fake_handle.read_region.return_value = np.full((1, 24, 32), 180, dtype=np.uint8)
        fake_reader = MagicMock()
        fake_reader.open.return_value = fake_handle

        service = DemoFilesService(media_service=media_service)
        with patch("app.services.ome.registry.OmeReaderRegistry") as registry_cls:
            registry_cls.return_value.get_reader.return_value = fake_reader
            files = service.build_demo_files(project_id=project_id, model_format=ModelFormat.OPENVINO)

        media_service.get_plane_binaries.assert_not_called()
        fake_handle.read_region.assert_called_once_with(level=1, z=2, t=1, channels=[0], output_size=None)

        by_name = {f.name: f.data for f in files}
        assert "image.jpg" in by_name
        with PILImage.open(BytesIO(by_name["image.jpg"])) as decoded:
            assert decoded.mode == "RGB"
            assert decoded.size == (32, 24)
            arr = np.array(decoded)
            assert abs(int(arr.mean()) - 180) <= 2


class TestDemoFilesServiceDatasetRevisionReuse:
    """Unit tests for reusing materialized OME planes from a model's training dataset revision."""

    @pytest.mark.parametrize("mode,pixel_value", [("RGB", (200, 120, 40)), ("L", 160)], ids=["rgb", "grayscale"])
    def test_ome_revision_materialized_png_reused_as_rgb_jpeg(
        self, tmp_path: Path, mode: str, pixel_value: tuple[int, int, int] | int
    ) -> None:
        from datetime import UTC, datetime

        from app.models import DatasetItemSubset
        from app.models.dataset_item_revision import DatasetRevisionItem
        from app.models.dataset_revision import DatasetRevision, DatasetRevisionCounts

        project_id = uuid4()
        revision_id = uuid4()
        sample_path = tmp_path / "plane.png"
        PILImage.new(mode, (32, 24), color=pixel_value).save(sample_path, format="PNG")

        revision = DatasetRevision(
            id=revision_id,
            name="Dataset (abc)",
            files_deleted=False,
            item_counts=DatasetRevisionCounts(total=3, training=1, validation=1, testing=1),
            size=1024,
            created_at=datetime.now(UTC),
        )
        item = DatasetRevisionItem(
            id=uuid4(),
            format=ImageFormat.PNG,
            image_path=sample_path,
            width=32,
            height=24,
            subset=DatasetItemSubset.TESTING,
        )

        media_service = MagicMock()
        media_service.list_media.side_effect = [[], []]  # No standard images or videos
        revision_service = MagicMock()
        revision_service.has_ome_projections.return_value = True
        revision_service.get_dataset_revision.return_value = revision
        revision_service.list_dataset_revision_items.return_value = ([item], 1)

        service = DemoFilesService(media_service=media_service, dataset_revision_service=revision_service)
        files = service.build_demo_files(
            project_id=project_id,
            model_format=ModelFormat.OPENVINO,
            dataset_revision_id=revision_id,
        )

        # Standard images and videos are checked first; live OME media is not queried once revision succeeds.
        assert media_service.list_media.call_count == 2
        revision_service.list_dataset_revision_items.assert_called_once_with(
            project_id=project_id,
            dataset_revision=revision,
            limit=1,
            offset=0,
            subsets=[DatasetItemSubset.TESTING],
        )

        by_name = {f.name: f.data for f in files}
        assert "image.jpg" in by_name
        with PILImage.open(BytesIO(by_name["image.jpg"])) as decoded:
            assert decoded.mode == "RGB"
            assert decoded.size == (32, 24)

    def test_standard_image_preserves_original_behavior_without_querying_revision(self, tmp_path: Path) -> None:
        from app.models.media import Image

        project_id = uuid4()
        revision_id = uuid4()
        img_path = tmp_path / "sample.jpg"
        img_bytes = b"\xff\xd8\xff\xe0fake-jpeg"
        img_path.write_bytes(img_bytes)

        standard_image = Image(
            id=uuid4(),
            project_id=project_id,
            type=MediaType.IMAGE,
            name="sample",
            format=ImageFormat.JPG,
            width=32,
            height=24,
            size=len(img_bytes),
            source_id=None,
        )
        media_service = MagicMock()
        media_service.list_media.return_value = [standard_image]
        media_service.get_media_binary_path.return_value = img_path
        revision_service = MagicMock()

        service = DemoFilesService(media_service=media_service, dataset_revision_service=revision_service)
        files = service.build_demo_files(
            project_id=project_id,
            model_format=ModelFormat.OPENVINO,
            dataset_revision_id=revision_id,
        )

        revision_service.has_ome_projections.assert_not_called()
        revision_service.get_dataset_revision.assert_not_called()
        by_name = {f.name: f.data for f in files}
        assert by_name["image.jpg"] == img_bytes

    def test_non_ome_revision_is_skipped(self) -> None:
        project_id = uuid4()
        revision_id = uuid4()

        media_service = MagicMock()
        media_service.list_media.return_value = []
        revision_service = MagicMock()
        revision_service.has_ome_projections.return_value = False

        service = DemoFilesService(media_service=media_service, dataset_revision_service=revision_service)
        files = service.build_demo_files(
            project_id=project_id,
            model_format=ModelFormat.OPENVINO,
            dataset_revision_id=revision_id,
        )

        revision_service.get_dataset_revision.assert_not_called()
        revision_service.list_dataset_revision_items.assert_not_called()
        assert media_service.list_media.call_count == 3
        assert "image.jpg" not in {f.name for f in files}

    def test_deleted_ome_revision_falls_back_to_live_media(self) -> None:
        from datetime import UTC, datetime

        from app.models.dataset_revision import DatasetRevision, DatasetRevisionCounts

        project_id = uuid4()
        revision_id = uuid4()
        revision = DatasetRevision(
            id=revision_id,
            name="Dataset (abc)",
            files_deleted=True,
            item_counts=DatasetRevisionCounts(total=3, training=1, validation=1, testing=1),
            size=0,
            created_at=datetime.now(UTC),
        )

        media_service = MagicMock()
        media_service.list_media.return_value = []
        revision_service = MagicMock()
        revision_service.has_ome_projections.return_value = True
        revision_service.get_dataset_revision.return_value = revision

        service = DemoFilesService(media_service=media_service, dataset_revision_service=revision_service)
        files = service.build_demo_files(
            project_id=project_id,
            model_format=ModelFormat.OPENVINO,
            dataset_revision_id=revision_id,
        )

        revision_service.list_dataset_revision_items.assert_not_called()
        assert media_service.list_media.call_count == 3
        assert "image.jpg" not in {f.name for f in files}
