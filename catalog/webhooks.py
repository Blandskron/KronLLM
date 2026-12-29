"""El webhook de una organización (T4-06): la dirección la fija quien administra (A-04).

Cada aviso va firmado con HMAC-SHA256 y un secreto que KronLLM crea y enseña una sola vez.
"""

import hashlib
import hmac
import secrets

from django.db import transaction

from audit.services import record
from catalog.models import Webhook
from catalog.services import MAX_URL, CatalogError, cipher
from core.cipher import Place
from core.net import NetworkError, parse
from core.secret import Secret
from tenancy.models import Organization

PREFIX = "whsec_"


def place(row: Webhook) -> Place:
    """Atado a la dirección: quien altere la base no puede llevarse los avisos firmados."""
    return Place("catalog.webhook", str(row.pk), row.url, str(row.organization_id))


def set_webhook(organization: Organization, url: str) -> Secret[str]:
    """Crea o cambia el webhook. Siempre con un secreto nuevo, que se devuelve una vez."""
    if len(url) > MAX_URL:
        raise CatalogError(f"la dirección tiene más de {MAX_URL} caracteres")
    try:
        parse(url)
    except NetworkError as error:
        raise CatalogError(str(error)) from None
    secret = Secret(PREFIX + secrets.token_urlsafe(32))
    with transaction.atomic():
        found = Webhook.objects.in_organization(organization).first()
        row = found or Webhook(organization=organization)
        row.url = url
        row.sealed = cipher().seal(secret, place(row))
        row.save()
        record("webhook.set", url, organization_id=organization.pk)
    return secret


def remove_webhook(organization: Organization) -> None:
    with transaction.atomic():
        if not Webhook.objects.in_organization(organization).delete()[0]:
            raise CatalogError("no hay ningún webhook")
        record("webhook.remove", "", organization_id=organization.pk)


def webhook(organization: Organization) -> Webhook | None:
    return Webhook.objects.in_organization(organization).first()


def open_webhook(row: Webhook) -> Secret[str]:
    return cipher().open(row.sealed, place(row))


def signature(secret: Secret[str], moment: int, body: bytes) -> str:
    """Como Stripe: ``t=<segundos>,v1=<hex>`` sobre ``<segundos>.<cuerpo>``. El receptor
    rechaza una marca vieja para que no le repitan un aviso."""
    signed = str(moment).encode() + b"." + body
    digest = hmac.new(secret.reveal().encode(), signed, hashlib.sha256).hexdigest()
    return f"t={moment},v1={digest}"


def renew_webhooks() -> int:
    """Pasa los secretos a la clave maestra actual, como ``renew_credentials``."""
    current, renewed = cipher(), 0
    for row in Webhook.objects.across_organizations():
        sealed = current.renew(row.sealed, place(row))
        if sealed is not None:
            Webhook.objects.across_organizations().filter(pk=row.pk).update(sealed=sealed)
            renewed += 1
    return renewed
