from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class SiteCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    timezone: str = Field(default="UTC", max_length=64)
    country_code: str = Field(default="US", min_length=2, max_length=2)
    controller_url: str = Field(default="http://192.168.1.10:8000", max_length=255)
    auto_adopt: bool = False


class SiteUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    timezone: str | None = Field(default=None, max_length=64)
    country_code: str | None = Field(default=None, min_length=2, max_length=2)
    controller_url: str | None = Field(default=None, max_length=255)
    auto_adopt: bool | None = None


class SiteRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    timezone: str
    country_code: str
    controller_url: str
    auto_adopt: bool
    created_at: datetime


class SiteCreateResponse(SiteRead):
    enrollment_token: str


class SiteTokenResponse(BaseModel):
    site_id: str
    name: str
    enrollment_token: str
