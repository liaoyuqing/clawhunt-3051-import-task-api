"""Target field catalogue and header matching rules per source type."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from app.core.enums import SourceType


def normalise_header(value: str) -> str:
    """Lowercase, strip punctuation and whitespace so headers compare reliably."""
    text = unicodedata.normalize("NFKC", str(value)).strip().lower()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text)


@dataclass(frozen=True)
class FieldSpec:
    name: str
    label: str
    required: bool = False
    aliases: tuple[str, ...] = ()
    kind: str = "text"

    @property
    def normalised_aliases(self) -> set[str]:
        values = {normalise_header(self.name), normalise_header(self.label), normalise_header(self.name.replace("_", ""))}
        values.update(normalise_header(alias) for alias in self.aliases)
        values.discard("")
        return values


@dataclass(frozen=True)
class SourceSchema:
    source_type: SourceType
    label: str
    business_key_field: str
    fields: tuple[FieldSpec, ...]
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def field_names(self) -> list[str]:
        return [spec.name for spec in self.fields]

    @property
    def required_fields(self) -> list[str]:
        return [spec.name for spec in self.fields if spec.required]

    def spec(self, name: str) -> FieldSpec | None:
        for item in self.fields:
            if item.name == name:
                return item
        return None


MEMBER_COMPANY_SCHEMA = SourceSchema(
    source_type=SourceType.MEMBER_COMPANY,
    label="Member company",
    business_key_field="company_code",
    fields=(
        FieldSpec("company_code", "Enterprise code", required=True, aliases=("code", "enterpriseid", "coded", "companycode", "memberno")),
        FieldSpec("company_name", "Enterprise name", required=True, aliases=("name", "companyname", "membername", "entname")),
        FieldSpec("industry", "Industry category", aliases=("sector", "industrytype")),
        FieldSpec("region", "Region", aliases=("city", "area", "province")),
        FieldSpec("room_no", "Room number", aliases=("room", "unit", "officeno")),
        FieldSpec("member_level", "Member level", aliases=("level", "tier", "grade")),
        FieldSpec("contact_name", "Primary contact", aliases=("contact", "linkman")),
        FieldSpec("contact_phone", "Contact phone", aliases=("phone", "mobile", "tel"), kind="phone"),
        FieldSpec("contract_start", "Contract start date", aliases=("startdate", "begindate"), kind="date"),
        FieldSpec("contract_end", "Contract end date", aliases=("enddate", "expiredate"), kind="date"),
        FieldSpec("annual_fee_cents", "Annual fee (cents)", aliases=("annualfee", "fee", "price"), kind="integer"),
    ),
)

MEMBER_CONTACT_SCHEMA = SourceSchema(
    source_type=SourceType.MEMBER_CONTACT,
    label="Member contact",
    business_key_field="contact_code",
    fields=(
        FieldSpec("contact_code", "Contact code", required=True, aliases=("code", "contactid", "personcode")),
        FieldSpec("company_code", "Enterprise code", required=True, aliases=("companycode", "companyname", "memberno")),
        FieldSpec("full_name", "Full name", required=True, aliases=("name", "contactname", "person")),
        FieldSpec("title", "Job title", aliases=("position", "role", "post")),
        FieldSpec("phone", "Phone", aliases=("mobile", "tel", "contactphone"), kind="phone"),
        FieldSpec("email", "Email", aliases=("mail", "emailaddress"), kind="email"),
        FieldSpec("is_primary", "Primary contact flag", aliases=("primary", "isdefault"), kind="boolean"),
    ),
)

RESOURCE_ASSET_SCHEMA = SourceSchema(
    source_type=SourceType.RESOURCE_ASSET,
    label="Resource asset",
    business_key_field="asset_code",
    fields=(
        FieldSpec("asset_code", "Asset code", required=True, aliases=("code", "resourcecode", "assetid")),
        FieldSpec("asset_name", "Asset name", required=True, aliases=("name", "resourcename", "title")),
        FieldSpec("asset_type", "Asset type", aliases=("type", "category", "kind")),
        FieldSpec("capacity", "Capacity", aliases=("seats", "capacityseats"), kind="integer"),
        FieldSpec("owner_company_code", "Owner enterprise code", aliases=("owner", "ownercode")),
        FieldSpec("floor", "Floor", aliases=("level", "floorno")),
    ),
)

SCHEMAS: dict[SourceType, SourceSchema] = {
    SourceType.MEMBER_COMPANY: MEMBER_COMPANY_SCHEMA,
    SourceType.MEMBER_CONTACT: MEMBER_CONTACT_SCHEMA,
    SourceType.RESOURCE_ASSET: RESOURCE_ASSET_SCHEMA,
}


def get_schema(source_type: SourceType) -> SourceSchema:
    return SCHEMAS[source_type]
