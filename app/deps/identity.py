"""Identity / tenant dependency *stub*.

The real implementation belongs to the IAM work item (S2-IAM: identity,
roles and data scope). This module is the single seam the import routes use,
so swapping the stub for the production provider only touches this file and
the dependency override used in tests.

Integration points with S2-IAM:
  1. ``AUTH_PROVIDER`` decides how a bearer token becomes a principal.
  2. The provider returns ``org_id`` and the list of ``site_ids`` the caller
     may read; the import service filters every query by them.
  3. Role requirements (``import:read``, ``import:write``, ``import:admin``)
     are declared per route and enforced by the injected principal.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field

from fastapi import Header, HTTPException, status


@dataclass(frozen=True)
class Principal:
    """Authenticated caller bound to one organization and a set of sites."""

    user_id: uuid.UUID
    org_id: uuid.UUID
    site_ids: tuple[uuid.UUID, ...]
    roles: tuple[str, ...] = field(default_factory=tuple)

    def assert_role(self, role: str) -> None:
        if role in self.roles or "import:admin" in self.roles:
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "FORBIDDEN",
                "message": f"Role {role!r} is required for this operation.",
                "detail": {"required_role": role},
            },
        )

    def assert_site(self, site_id: uuid.UUID) -> None:
        if site_id in self.site_ids:
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "FORBIDDEN",
                "message": "The current principal has no data scope on the requested site.",
                "detail": {"site_id": str(site_id)},
            },
        )


STUB_USER_ID = uuid.uuid5(uuid.NAMESPACE_URL, "import-stub/principal")
STUB_ORG_ID = uuid.uuid5(uuid.NAMESPACE_URL, "import-stub/org")
STUB_SITE_ID = uuid.uuid5(uuid.NAMESPACE_URL, "import-stub/site")
STUB_SECOND_SITE_ID = uuid.uuid5(uuid.NAMESPACE_URL, "import-stub/site-secondary")


def _stub_principal() -> Principal:
    return Principal(
        user_id=STUB_USER_ID,
        org_id=STUB_ORG_ID,
        site_ids=(STUB_SITE_ID, STUB_SECOND_SITE_ID),
        roles=("import:read", "import:write", "import:admin"),
    )


def get_current_principal(authorization: str | None = Header(default=None)) -> Principal:
    """Resolve the calling principal.

    Stub behaviour: every request resolves to the same synthetic principal,
    whatever bearer token (or none) is supplied. When ``IAM_TRUST_HEADER`` is
    ``1`` the stub additionally honours the ``X-Stub-Org-Id`` / ``X-Stub-Site-Ids``
    headers so integration environments can impersonate a tenant. Both switches
    disappear once the S2-IAM provider is wired in.
    """
    if os.environ.get("IAM_TRUST_HEADER") != "1":
        return _stub_principal()
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail={
            "code": "IAM_PROVIDER_PENDING",
            "message": "Header based impersonation needs the S2-IAM provider, which is not wired in this build.",
            "detail": {"authorization_present": authorization is not None},
        },
    )


__all__ = [
    "Principal",
    "get_current_principal",
    "STUB_USER_ID",
    "STUB_ORG_ID",
    "STUB_SITE_ID",
    "STUB_SECOND_SITE_ID",
]
