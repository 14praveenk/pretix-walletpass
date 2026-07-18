import json
import re
import time
from collections import OrderedDict
from typing import Tuple

from django import forms
from django.core.exceptions import ImproperlyConfigured
from django.core.validators import RegexValidator
from django.utils.translation import gettext_lazy as _
from google.auth import jwt
from google.oauth2 import service_account
from pretix.base.models import OrderPosition
from pretix.base.pdf import get_seat
from pretix.base.ticketoutput import BaseTicketOutput


SAVE_URL = "https://pay.google.com/gp/v/save/{}"
MAX_SAFE_JWT_LENGTH = 1800


def localized(value: str) -> dict:
    return {
        "defaultValue": {
            "language": "en-US",
            "value": str(value),
        }
    }


def identifier_part(value) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]", "_", str(value))


class GoogleWalletOutput(BaseTicketOutput):
    identifier = "googlewallet"
    verbose_name = "Google Wallet"
    download_button_icon = "fa-google"
    download_button_text = _("Add to Google Wallet")
    multi_download_enabled = False
    preview_allowed = False

    @property
    def settings_form_fields(self) -> dict:
        return OrderedDict(
            list(super().settings_form_fields.items())
            + [
                (
                    "issuer_name",
                    forms.CharField(
                        label=_("Issuer name"),
                        help_text=_(
                            "Short brand name shown on the pass. Defaults to the organizer name."
                        ),
                        max_length=20,
                        required=False,
                    ),
                ),
                (
                    "venue_name",
                    forms.CharField(
                        label=_("Venue name"),
                        help_text=_(
                            "Defaults to the event location. Leave blank for online events."
                        ),
                        required=False,
                    ),
                ),
                (
                    "bg_color",
                    forms.CharField(
                        label=_("Pass background color"),
                        validators=[
                            RegexValidator(
                                regex=r"^#[0-9a-fA-F]{6}$",
                                message=_(
                                    "Enter a hexadecimal color, for example #1D4ED8."
                                ),
                            )
                        ],
                        required=False,
                        widget=forms.TextInput(
                            attrs={
                                "class": "colorpickerfield no-contrast",
                                "placeholder": "#RRGGBB",
                            }
                        ),
                    ),
                ),
            ]
        )

    def _credentials(self):
        raw_key = self.event.settings.get(
            "walletpass_google_service_account"
        ) or self.event.settings.get("wallet_key_file")
        issuer_id = str(
            self.event.settings.get("walletpass_google_issuer_id")
            or self.event.settings.get("ticketoutput_wallet_issuer_id")
            or ""
        ).strip()
        if not raw_key or not issuer_id:
            raise ImproperlyConfigured(
                "Google Wallet issuer ID and service-account key are required."
            )
        try:
            key_data = json.loads(raw_key)
            credentials = service_account.Credentials.from_service_account_info(
                key_data
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ImproperlyConfigured(
                "The Google Wallet service-account key is invalid."
            ) from exc
        return credentials, identifier_part(issuer_id)

    def _payloads(self, position: OrderPosition, issuer_id: str, compact=False):
        order = position.order
        ev = position.subevent or order.event
        tz = order.event.timezone
        program_times = list(position.item.program_times.all())
        start = (
            min(pt.start for pt in program_times)
            if program_times
            else position.valid_from or ev.date_from
        )
        end = (
            max(pt.end for pt in program_times)
            if program_times
            else position.valid_until or ev.date_to
        )

        class_suffix = "pretix_{}_{}_{}".format(
            order.event.organizer_id,
            order.event.pk,
            ev.pk if position.subevent else "event",
        )
        object_suffix = "pretix_{}_{}".format(order.event.pk, position.pk)
        class_id = f"{issuer_id}.{identifier_part(class_suffix)}"
        object_id = f"{issuer_id}.{identifier_part(object_suffix)}"

        issuer_name = str(
            self.settings.get("issuer_name") or order.event.organizer
        )[:20]
        ticket_type = str(position.item.name)
        if position.variation:
            ticket_type += " - " + str(position.variation)

        event_class = {
            "id": class_id,
            "issuerName": issuer_name,
            "reviewStatus": "UNDER_REVIEW",
            "eventName": localized(str(ev.name)[:80]),
        }
        event_object = {
            "id": object_id,
            "classId": class_id,
            "state": "ACTIVE",
            "barcode": {
                "type": "QR_CODE",
                "value": position.secret,
                "alternateText": position.secret,
            },
            "ticketNumber": f"{order.code}-{position.positionid}",
            "ticketType": localized(ticket_type[:80]),
        }

        if not compact:
            event_class["eventId"] = class_suffix
            event_class["dateTime"] = {
                "start": start.astimezone(tz).isoformat()
            }
            if end:
                event_class["dateTime"]["end"] = end.astimezone(tz).isoformat()

            location = str(ev.location).strip()[:200]
            venue_name = str(self.settings.get("venue_name") or location).strip()[:80]
            if location and venue_name:
                event_class["venue"] = {
                    "name": localized(venue_name),
                    "address": localized(location),
                }

            color = self.settings.get("bg_color")
            if color:
                event_object["hexBackgroundColor"] = color
            if position.attendee_name:
                event_object["ticketHolderName"] = position.attendee_name[:120]
            event_object["reservationInfo"] = {"confirmationCode": order.code}

            if ev.seating_plan_id is not None:
                seat = get_seat(position)
                if seat:
                    event_object["seatInfo"] = {"seat": localized(str(seat))}

        return event_class, event_object

    def _signed_token(self, credentials, event_class, event_object) -> str:
        claims = {
            "iss": credentials.service_account_email,
            "aud": "google",
            "typ": "savetowallet",
            "iat": int(time.time()),
            "origins": [],
            "payload": {
                "eventTicketClasses": [event_class],
                "eventTicketObjects": [event_object],
            },
        }
        token = jwt.encode(credentials.signer, claims)
        return token.decode("utf-8") if isinstance(token, bytes) else token

    def generate(self, position: OrderPosition) -> Tuple[str, str, str]:
        credentials, issuer_id = self._credentials()
        event_class, event_object = self._payloads(position, issuer_id)
        token = self._signed_token(credentials, event_class, event_object)
        if len(token) > MAX_SAFE_JWT_LENGTH:
            event_class, event_object = self._payloads(
                position, issuer_id, compact=True
            )
            token = self._signed_token(credentials, event_class, event_object)
        return "google-wallet.url", "text/uri-list", SAVE_URL.format(token)
