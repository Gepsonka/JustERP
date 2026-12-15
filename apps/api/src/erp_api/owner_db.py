"""The platform's owner database connection (``DATABASE_URL``), optional.

A few platform paths work on owner connections, like the CLI: runtime
frontend bundles, module catalog writes and runtime module installs. A
deployment may withhold the owner URL from the api (the Helm chart only
passes it when ``database.ownerUrl`` is set, because it widens the pod's
privileges); those paths then answer 503 ``feature_unavailable`` problem+json
instead of failing on a connection, and everything else keeps working.
"""

from __future__ import annotations

import os
from typing import Final

from erp_core import errors

__all__ = ["OWNER_CONNECTION_FEATURE", "owner_dsn"]

#: Feature id reported in the 503 problem's ``details``.
OWNER_CONNECTION_FEATURE: Final[str] = "platform.owner_connection"


def owner_dsn() -> str:
    """The owner Postgres URL, or :class:`errors.FeatureUnavailable` (HTTP 503)."""
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise errors.FeatureUnavailable(
            "This deployment has no owner database connection configured (DATABASE_URL):"
            " runtime module installs, module catalog changes and runtime frontend bundles"
            " are unavailable.",
            feature=OWNER_CONNECTION_FEATURE,
            reason="DATABASE_URL is not set for the api",
        )
    return url
