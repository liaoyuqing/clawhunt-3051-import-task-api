"""Shared response envelopes."""

from __future__ import annotations

from datetime import datetime
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageMeta(BaseModel):
    """Pagination metadata."""

    model_config = ConfigDict(extra="forbid")

    page: int = Field(ge=1, description="1-based page number.")
    page_size: int = Field(ge=1, le=200, description="Items per page.")
    total: int = Field(ge=0, description="Total matching items across all pages.")
    total_pages: int = Field(ge=0, description="Number of pages for the current filters.")


class Page(BaseModel, Generic[T]):
    """Paginated collection response."""

    model_config = ConfigDict(extra="forbid")

    items: list[T] = Field(description="Items on the current page.")
    page: int = Field(ge=1, description="1-based page number.")
    page_size: int = Field(ge=1, le=200, description="Items per page.")
    total: int = Field(ge=0, description="Total matching items across all pages.")
    total_pages: int = Field(ge=0, description="Number of pages for the current filters.")


class AcceptedResponse(BaseModel):
    """Returned by endpoints that schedule asynchronous work (HTTP 202)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="Import batch id (UUID).")
    status: str = Field(description="Batch status right after the job was scheduled.")
    task: str = Field(description="Name of the scheduled background task.")
    accepted_at: datetime = Field(description="UTC timestamp at which the job was accepted.")
    reason: str | None = Field(default=None, description="Reason recorded with the request (rollback only).")
