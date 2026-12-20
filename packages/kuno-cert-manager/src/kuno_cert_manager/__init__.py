"""cert-manager CRD views for kuno."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kuno.ext import (
    DEFAULT_EXTRA_CAPS,
    ActionContext,
    CustomRow,
    ExtraColumn,
    ExtraRegistry,
    ExtraResourceSpec,
    ResourceApiSpec,
    age_seconds,
    as_map,
    condition_field,
    format_age,
    nested,
    short,
    text,
)
from kuno.models import ExplorerView

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

API_PREFIX = "/apis/cert-manager.io/v1"
ACME_API_PREFIX = "/apis/acme.cert-manager.io/v1"
_GROUP = "cert-manager"
_STATUS_LIMIT = 48
_ISSUER_LIMIT = 25
_SECRET_LIMIT = 18


def _format_date(value: str) -> str:
    if (
        len(value) >= 10
        and value[4] == "-"
        and value[7] == "-"
        and (len(value) == 10 or value[10] in {"T", " "})
    ):
        return value[:10]
    return short(value, 16) if value != "-" else "-"


def _issuer_ref(raw: Mapping[str, object]) -> str:
    ref = as_map(nested(raw, "spec", "issuerRef"))
    issuer_name = text(ref.get("name"), "")
    if not issuer_name:
        return "-"
    issuer_kind = text(ref.get("kind"), "")
    return f"{issuer_kind}/{issuer_name}" if issuer_kind else issuer_name


def _issuer_type(raw: Mapping[str, object]) -> str:
    spec = as_map(raw.get("spec"))
    return ", ".join(sorted(spec)) if spec else "-"


def _parse_certificate(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    ready = text(condition_field(raw, "Ready"))
    secret = text(nested(raw, "spec", "secretName"))
    issuer = _issuer_ref(raw)
    not_after = text(nested(raw, "status", "notAfter"))
    age = age_seconds(raw, now)
    age_text = format_age(age)
    name_style = "bold red" if ready != "True" else ""
    return CustomRow(
        name=name,
        kind="certificate",
        namespace=namespace,
        cells={
            "ready": ready,
            "secret": short(secret, _SECRET_LIMIT) if secret != "-" else "-",  # noqa: S105
            "issuer": short(issuer, _ISSUER_LIMIT) if issuer != "-" else "-",
            "not_after": _format_date(not_after),
            "age": age_text,
        },
        sort_values={"ready": ready, "age": 0 if age is None else age},
        details=(
            ("ready", ready),
            ("secret", secret),
            ("issuer", issuer),
            ("not after", not_after),
            ("age", age_text),
        ),
        name_style=name_style,
        raw=dict(raw),
    )


async def _open_secret(ctx: ActionContext) -> str | None:
    secret_name = text(nested(ctx.raw, "spec", "secretName"), "")
    if not secret_name:
        ctx.notify(f"No secret configured for certificate/{ctx.name}", "warning")
        return None
    ctx.navigate(ExplorerView.SECRETS, secret_name)
    return None


def _parse_certificaterequest(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    approved = text(condition_field(raw, "Approved"))
    ready = text(condition_field(raw, "Ready"))
    issuer = _issuer_ref(raw)
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="certificaterequest",
        namespace=namespace,
        cells={"approved": approved, "ready": ready, "issuer": issuer, "age": age_text},
        sort_values={"ready": ready, "age": 0 if age is None else age},
        details=(
            ("approved", approved),
            ("ready", ready),
            ("issuer", issuer),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _parse_issuer_row(raw: Mapping[str, object], now: datetime, kind: str) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    ready = text(condition_field(raw, "Ready"))
    issuer_type = _issuer_type(raw)
    status_full = text(condition_field(raw, "Ready", "message"))
    status = short(status_full, _STATUS_LIMIT) if status_full != "-" else "-"
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind=kind,
        namespace=namespace,
        cells={"ready": ready, "type": issuer_type, "status": status, "age": age_text},
        sort_values={"ready": ready, "age": 0 if age is None else age},
        details=(
            ("ready", ready),
            ("type", issuer_type),
            ("status", status_full),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


def _parse_issuer(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    return _parse_issuer_row(raw, now, "issuer")


def _parse_clusterissuer(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    return _parse_issuer_row(raw, now, "clusterissuer")


def _challenge_solver(raw: Mapping[str, object]) -> str:
    solver = as_map(nested(raw, "spec", "solver"))
    keys = [key for key in solver if key != "selector"]
    return ", ".join(sorted(keys)) if keys else "-"


def _parse_challenge(raw: Mapping[str, object], now: datetime) -> CustomRow | None:
    name = text(nested(raw, "metadata", "name"), "")
    if not name:
        return None
    namespace = text(nested(raw, "metadata", "namespace"), "")
    state = text(nested(raw, "status", "state"))
    domain = text(nested(raw, "spec", "dnsName"))
    solver = _challenge_solver(raw)
    reason_full = text(nested(raw, "status", "reason"))
    reason = short(reason_full, _STATUS_LIMIT) if reason_full != "-" else "-"
    age = age_seconds(raw, now)
    age_text = format_age(age)
    return CustomRow(
        name=name,
        kind="challenge",
        namespace=namespace,
        cells={
            "state": state,
            "domain": domain,
            "solver": solver,
            "reason": reason,
            "age": age_text,
        },
        sort_values={"state": state, "age": 0 if age is None else age},
        details=(
            ("state", state),
            ("domain", domain),
            ("solver", solver),
            ("reason", reason_full),
            ("age", age_text),
        ),
        raw=dict(raw),
    )


_CERTIFICATES_SPEC = ExtraResourceSpec(
    view_id="cert-manager:certificates",
    title="Certificates",
    singular="certificate",
    api_spec=ResourceApiSpec(API_PREFIX, "certificates", "Certificate"),
    columns=(
        ExtraColumn("Ready", "ready", sortable=True),
        ExtraColumn("Secret", "secret"),
        ExtraColumn("Issuer", "issuer"),
        ExtraColumn("Not After", "not_after"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_certificate,
    command="certificates",
    aliases=("cert", "certs"),
    description="List cert-manager Certificates",
    on_select=_open_secret,
    group_name=_GROUP,
)

_CERTIFICATEREQUESTS_SPEC = ExtraResourceSpec(
    view_id="cert-manager:certificaterequests",
    title="CertificateRequests",
    singular="certificaterequest",
    api_spec=ResourceApiSpec(API_PREFIX, "certificaterequests", "CertificateRequest"),
    columns=(
        ExtraColumn("Approved", "approved"),
        ExtraColumn("Ready", "ready", sortable=True),
        ExtraColumn("Issuer", "issuer"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_certificaterequest,
    command="certificaterequests",
    aliases=("cr",),
    description="List cert-manager CertificateRequests",
    group_name=_GROUP,
)

_ISSUERS_SPEC = ExtraResourceSpec(
    view_id="cert-manager:issuers",
    title="Issuers",
    singular="issuer",
    api_spec=ResourceApiSpec(API_PREFIX, "issuers", "Issuer"),
    columns=(
        ExtraColumn("Ready", "ready", sortable=True),
        ExtraColumn("Type", "type"),
        ExtraColumn("Status", "status"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_issuer,
    command="issuers",
    aliases=("issuer",),
    description="List cert-manager Issuers",
    group_name=_GROUP,
)

_CLUSTERISSUERS_SPEC = ExtraResourceSpec(
    view_id="cert-manager:clusterissuers",
    title="ClusterIssuers",
    singular="clusterissuer",
    api_spec=ResourceApiSpec(API_PREFIX, "clusterissuers", "ClusterIssuer", namespaced=False),
    columns=(
        ExtraColumn("Ready", "ready", sortable=True),
        ExtraColumn("Type", "type"),
        ExtraColumn("Status", "status"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_clusterissuer,
    command="clusterissuers",
    aliases=("cissuer",),
    description="List cert-manager ClusterIssuers",
    capabilities=DEFAULT_EXTRA_CAPS - {"events"},
    group_name=_GROUP,
)

_CHALLENGES_SPEC = ExtraResourceSpec(
    view_id="cert-manager:challenges",
    title="Challenges",
    singular="challenge",
    api_spec=ResourceApiSpec(ACME_API_PREFIX, "challenges", "Challenge"),
    columns=(
        ExtraColumn("State", "state", sortable=True),
        ExtraColumn("Domain", "domain"),
        ExtraColumn("Solver", "solver"),
        ExtraColumn("Reason", "reason"),
        ExtraColumn("Age", "age", sortable=True),
    ),
    parse_row=_parse_challenge,
    command="challenges",
    aliases=("challenge",),
    description="List ACME Challenges",
    group_name=_GROUP,
)


def register(registry: ExtraRegistry) -> None:
    """Register cert-manager views into ``registry``."""
    registry.register(_CERTIFICATES_SPEC)
    registry.register(_CERTIFICATEREQUESTS_SPEC)
    registry.register(_ISSUERS_SPEC)
    registry.register(_CLUSTERISSUERS_SPEC)
    registry.register(_CHALLENGES_SPEC)
