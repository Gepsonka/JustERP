from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class RemoteModuleManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    title: str
    version: str
    base_url: str
