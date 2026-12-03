# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from starlette.responses import Response, StreamingResponse

from app.api.dependencies import get_media_service, get_ome_rendering_service, get_project
from app.api.schemas.media import AnnotatedOmePlane, MediaAnnotations, OmeChannelViewResponse, OmePlanesWithPagination
from app.api.validators import MediaID
from app.core.models import Pagination
from app.models import Project, Region
from app.models.ome import OmeChannelSettings, OmeImageMetadata
from app.services import MediaService
from app.services.base import InvalidImageError
from app.services.ome.rendering import (
    InvalidChannelViewError,
    InvalidRenderSelectionError,
    OmeRenderingService,
    RenderFormat,
    parse_channel_override,
)

router = APIRouter(prefix="/api/projects/{project_id}/dataset/media", tags=["Media"])

OME_RENDER_RESPONSE_HEADERS: dict[str, Any] = {
    "ETag": {"description": "Quoted hash of the source and effective display settings.", "schema": {"type": "string"}},
    "Cache-Control": {
        "description": "Private caching policy for saved or explicit settings.",
        "schema": {"type": "string"},
    },
}


@router.get(
    "/{media_id}/planes",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Media is not OME or z/t is out of range"},
        status.HTTP_404_NOT_FOUND: {"description": "Project or media not found"},
    },
)
def list_ome_planes(
    project: Annotated[Project, Depends(get_project)],
    media_id: MediaID,
    media_service: Annotated[MediaService, Depends(get_media_service)],
    z: Annotated[int | None, Query(description="Filter by Z index")] = None,
    t: Annotated[int | None, Query(description="Filter by T index")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> OmePlanesWithPagination:
    """List annotated planes with their labels, ordered by T then Z; empty annotations count."""
    try:
        planes, total = media_service.list_annotated_ome_planes(
            project.id, media_id, z=z, t=t, limit=limit, offset=offset
        )
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error
    return OmePlanesWithPagination(
        items=[
            AnnotatedOmePlane(
                media_id=plane.id,
                ome_image_id=plane.ome_image_id,
                z_index=plane.z_index,
                t_index=plane.t_index,
                annotation_data=MediaAnnotations.model_validate(
                    {
                        "media_id": plane.id,
                        "annotations": item.annotation_data,
                        "user_reviewed": item.user_reviewed,
                        "prediction_model_id": item.prediction_model_id,
                        "subset": item.subset,
                    }
                ),
            )
            for item, plane in planes
        ],
        pagination=Pagination(limit=limit, offset=offset, total=total, count=len(planes)),
    )


@router.get(
    "/{media_id}/ome",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Media is not an OME image"},
        status.HTTP_404_NOT_FOUND: {"description": "Project or media not found"},
    },
)
def get_ome_image_info(
    project: Annotated[Project, Depends(get_project)],
    media_id: MediaID,
    media_service: Annotated[MediaService, Depends(get_media_service)],
    include_raw_metadata: Annotated[
        bool,
        Query(description="Include verbatim container metadata (e.g. OME-XML), which can be multi-megabyte."),
    ] = False,
) -> OmeImageMetadata:
    """Get OME dimensions, channels, pyramid levels, provenance and fixed training projection."""
    try:
        return media_service.get_ome_image_info(project.id, media_id, include_raw_metadata=include_raw_metadata)
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error


@router.get(
    "/{media_id}/channel-view",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Media is not an OME image"},
        status.HTTP_404_NOT_FOUND: {"description": "Project or media not found"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "OME pixels cannot be read to compute display defaults"},
    },
)
def get_ome_channel_view(
    project: Annotated[Project, Depends(get_project)],
    media_id: MediaID,
    rendering_service: Annotated[OmeRenderingService, Depends(get_ome_rendering_service)],
) -> OmeChannelViewResponse:
    """Get saved channel colors and windows, or sampled server defaults."""
    try:
        view = rendering_service.get_channel_view(project.id, media_id)
        return OmeChannelViewResponse.model_validate(view, from_attributes=True)
    except InvalidImageError as error:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error


@router.put(
    "/{media_id}/channel-view",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Media is not an OME image"},
        status.HTTP_404_NOT_FOUND: {"description": "Project or media not found"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "Invalid channel indices, colors or intensity windows"},
    },
)
def set_ome_channel_view(
    project: Annotated[Project, Depends(get_project)],
    media_id: MediaID,
    rendering_service: Annotated[OmeRenderingService, Depends(get_ome_rendering_service)],
    body: OmeChannelSettings,
) -> OmeChannelViewResponse:
    """Replace display settings without changing immutable training preprocessing."""
    try:
        view = rendering_service.set_channel_view(project.id, media_id, body)
        return OmeChannelViewResponse.model_validate(view, from_attributes=True)
    except InvalidChannelViewError as error:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error


@router.delete(
    "/{media_id}/channel-view",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "Media is not an OME image"},
        status.HTTP_404_NOT_FOUND: {"description": "Project or media not found"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "OME pixels cannot be read to compute display defaults"},
    },
)
def reset_ome_channel_view(
    project: Annotated[Project, Depends(get_project)],
    media_id: MediaID,
    rendering_service: Annotated[OmeRenderingService, Depends(get_ome_rendering_service)],
) -> OmeChannelViewResponse:
    """Reset display settings to server-computed defaults without changing immutable training preprocessing."""
    try:
        view = rendering_service.reset_channel_view(project.id, media_id)
        return OmeChannelViewResponse.model_validate(view, from_attributes=True)
    except InvalidImageError as error:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error


def _parse_render_region(x: int | None, y: int | None, w: int | None, h: int | None) -> Region | None:
    """Validate and construct a level-local region from all-or-nothing query coordinates."""
    if x is None and y is None and w is None and h is None:
        return None
    if x is None or y is None or w is None or h is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Region parameters x, y, w, and h must all be provided together.",
        )
    return Region(x=x, y=y, width=w, height=h)


def _close_chunk_iterator(chunks: Iterator[bytes]) -> None:
    """Close a generator-backed chunk iterator if it exposes ``close()``."""
    close = getattr(chunks, "close", None)
    if callable(close):
        close()


def _stream_png_response(chunks: Iterator[bytes], headers: dict[str, str]) -> StreamingResponse:
    """Prime the PNG chunk stream so decode/budget errors become HTTP 422 before headers are sent."""
    try:
        first_chunk = next(chunks)
    except (InvalidImageError, InvalidRenderSelectionError) as error:
        _close_chunk_iterator(chunks)
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)) from error
    except StopIteration:
        first_chunk = b""
    except BaseException:
        _close_chunk_iterator(chunks)
        raise

    def _stream() -> Iterator[bytes]:
        try:
            if first_chunk:
                yield first_chunk
            yield from chunks
        finally:
            _close_chunk_iterator(chunks)

    return StreamingResponse(_stream(), media_type="image/png", headers=headers)


@router.get(
    "/{media_id}/render",
    response_class=Response,
    responses={
        status.HTTP_200_OK: {
            "description": "Rendered OME plane",
            "content": {
                "image/png": {"schema": {"type": "string", "format": "binary"}},
                "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
            },
            "headers": OME_RENDER_RESPONSE_HEADERS,
        },
        status.HTTP_304_NOT_MODIFIED: {
            "description": "Effective display settings and source are unchanged",
            "headers": OME_RENDER_RESPONSE_HEADERS,
        },
        status.HTTP_400_BAD_REQUEST: {"description": "Media is not OME or the channel override is malformed"},
        status.HTTP_404_NOT_FOUND: {"description": "Project or media not found"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid pyramid level, plane selection, render memory budget exceeded or unreadable pixels"
        },
    },
)
def render_ome_plane(  # noqa: PLR0913
    project: Annotated[Project, Depends(get_project)],
    media_id: MediaID,
    rendering_service: Annotated[OmeRenderingService, Depends(get_ome_rendering_service)],
    z: Annotated[int, Query(ge=0)] = 0,
    t: Annotated[int, Query(ge=0)] = 0,
    level: Annotated[int, Query(ge=0)] = 0,
    c: Annotated[
        str | None, Query(description="Zero-based index|min:max$RRGGBB entries; empty hides all channels.")
    ] = None,
    max_size: Annotated[
        int | None,
        Query(
            ge=1,
            le=16384,
            description="Downsample to fit this maximum side length; render memory budget also applies.",
        ),
    ] = None,
    x: Annotated[
        int | None,
        Query(ge=0, description="Level-local region left offset; must be supplied together with y, w, and h."),
    ] = None,
    y: Annotated[
        int | None,
        Query(ge=0, description="Level-local region top offset; must be supplied together with x, w, and h."),
    ] = None,
    w: Annotated[
        int | None,
        Query(ge=1, description="Level-local region width; must be supplied together with x, y, and h."),
    ] = None,
    h: Annotated[
        int | None,
        Query(ge=1, description="Level-local region height; must be supplied together with x, y, and w."),
    ] = None,
    output_format: Annotated[
        RenderFormat,
        Query(
            alias="format",
            description="Output image format ('png' streamed in chunks or faster lossy 'jpeg' for previews).",
        ),
    ] = "png",
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    """Render a plane or level-local region with saved settings or a non-persistent channel override."""
    region = _parse_render_region(x, y, w, h)
    try:
        override = parse_channel_override(c) if c is not None else None
        selection = rendering_service.resolve_render(
            project.id,
            media_id,
            z=z,
            t=t,
            level=level,
            override=override,
            max_size=max_size,
            output_format=output_format,
            region=region,
        )
    except (InvalidImageError, InvalidRenderSelectionError) as error:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error)) from error
    headers = {
        "ETag": selection.etag,
        "Cache-Control": "private, no-cache" if c is None else "private, max-age=31536000, immutable",
    }
    if if_none_match is not None and any(
        tag.strip().removeprefix("W/") in ("*", selection.etag) for tag in if_none_match.split(",")
    ):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    if selection.output_format == "jpeg":
        try:
            content = rendering_service.render(selection)
        except (InvalidImageError, InvalidRenderSelectionError) as error:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)) from error
        return Response(content=content, media_type="image/jpeg", headers=headers)
    return _stream_png_response(rendering_service.stream_render(selection), headers)
