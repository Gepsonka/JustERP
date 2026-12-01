"""Manifest model a remote module serves to the platform."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class RemoteModuleManifest(BaseModel):
    """What a remote module declares about itself."""

    model_config = ConfigDict(extra="forbid")

    name: str
    title: str
    version: str
    base_url: str
