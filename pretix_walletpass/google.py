import json
import re
import time
from collections import OrderedDict
from typing import Tuple
from urllib.parse import quote, urljoin

from django import forms
from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured
from django.core.files import File
from django.core.files.storage import default_storage
from django.core.validators import RegexValidator
from django.utils.translation import gettext_lazy as _
from google.auth import jwt
from google.auth.exceptions import TransportError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account
from pretix.base.models import OrderPosition
from pretix.base.pdf import get_seat
from pretix.base.ticketoutput import BaseTicketOutput
from requests import RequestException

from .forms import PNGImageField


SAVE_URL = "https://pay.google.com/gp/v/save/{}"
WALLET_API_BASE = "https://walletobjects.googleapis.com/walletobjects/v1"
WALLET_API_SCOPE = "https://www.googleapis.com/auth/wallet_object.issuer"
WALLET_API_TIMEOUT = 15


def localized(value: str) -> dict:
    return {
        "defaultValue": {
            "language": "en-US",
            "value": str(value),
        }
    }


def identifier_part(value) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]", "_", str(value))


def google_image(uri: str, description: str) -> dict:
    return {
        "sourceUri": {"uri": uri},
        "contentDescription": localized(description),
    }


class GoogleWalletAPIError(ImproperlyConfigured):
    pass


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
                (
                    "logo",
                    PNGImageField(
                        label=_("Google Wallet logo"),
                        help_text=_(
                            "Square PNG displayed in the pass header. Google recommends "
                            "at least 660 x 660 pixels with 15% safe-area padding."
                        ),
                        required=False,
                    ),
                ),
                (
                    "wide_logo",
                    PNGImageField(
                        label=_("Google Wallet wide logo"),
                        help_text=_(
                            "Optional transparent header logo. Google recommends 1280 x "
                            "400 pixels (16:5). This replaces the circular logo and issuer "
                            "name on supported devices. Upload a square logo as well for the "
                            "best list and fallback presentation."
                        ),
                        required=False,
                    ),
                ),
                (
                    "hero",
                    PNGImageField(
                        label=_("Google Wallet hero image"),
                        help_text=_(
                            "Full-width event artwork. Google recommends a 1032 x 812 "
                            "pixel PNG with important content away from the edges."
                        ),
                        required=False,
                    ),
                ),
                (
                    "additional_image",
                    PNGImageField(
                        label=_("Google Wallet additional image"),
                        help_text=_(
                            "Optional full-width image shown in the pass details below "
                            "the hero. Google recommends at least 1860 pixels wide."
                        ),
                        required=False,
                    ),
                ),
                (
                    "fine_print",
                    forms.CharField(
                        label=_("Terms and conditions"),
                        help_text=_("Optional fine print shown in the pass details."),
                        required=False,
                        widget=forms.Textarea(attrs={"rows": 4}),
                    ),
                ),
                (
                    "website_url",
                    forms.URLField(
                        label=_("Pass website URL"),
                        help_text=_(
                            "Optional link shown in the pass details, such as the event "
                            "or organizer website."
                        ),
                        required=False,
                    ),
                ),
                (
                    "website_label",
                    forms.CharField(
                        label=_("Pass website label"),
                        help_text=_("Defaults to Event website."),
                        max_length=30,
                        required=False,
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
                key_data,
                scopes=[WALLET_API_SCOPE],
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ImproperlyConfigured(
                "The Google Wallet service-account key is invalid."
            ) from exc
        return credentials, identifier_part(issuer_id)

    def _asset_url(self, key: str):
        asset = self.settings.get(key, as_type=File)
        if not asset:
            return None
        storage_url = getattr(asset, "url", None)
        if not storage_url:
            storage_url = default_storage.url(getattr(asset, "name", str(asset)))
        absolute_url = urljoin(f"{django_settings.SITE_URL}/", storage_url)
        if not absolute_url.lower().startswith("https://"):
            raise ImproperlyConfigured(
                "Google Wallet artwork must be available through a public HTTPS URL."
            )
        return absolute_url

    @staticmethod
    def _api_error_message(response) -> str:
        try:
            data = response.json()
            return str(data.get("error", {}).get("message") or data)[:500]
        except (TypeError, ValueError):
            return str(getattr(response, "text", ""))[:500]

    def _upsert_resource(self, session, collection: str, payload: dict):
        resource_id = quote(payload["id"], safe="._-")
        collection_url = f"{WALLET_API_BASE}/{collection}"
        resource_url = f"{collection_url}/{resource_id}"

        # A full update keeps Google authoritative to the current pretix settings,
        # including removing artwork or optional fields an administrator has cleared.
        response = session.put(
            resource_url,
            json=payload,
            timeout=WALLET_API_TIMEOUT,
        )
        if response.status_code == 404:
            response = session.post(
                collection_url,
                json=payload,
                timeout=WALLET_API_TIMEOUT,
            )
            # Another concurrent ticket request may have created it first.
            if response.status_code == 409:
                response = session.put(
                    resource_url,
                    json=payload,
                    timeout=WALLET_API_TIMEOUT,
                )

        if not 200 <= response.status_code < 300:
            raise GoogleWalletAPIError(
                "Google Wallet API rejected the {} update (HTTP {}): {}".format(
                    collection,
                    response.status_code,
                    self._api_error_message(response),
                )
            )
        return response.json()

    def _sync_api(self, credentials, event_class: dict, event_object: dict):
        try:
            with AuthorizedSession(credentials) as session:
                self._upsert_resource(session, "eventTicketClass", event_class)
                self._upsert_resource(session, "eventTicketObject", event_object)
        except (RequestException, TransportError) as exc:
            raise GoogleWalletAPIError(
                "Could not connect to the Google Wallet API."
            ) from exc

    def _apply_artwork(self, event_class: dict):
        logo_uri = self._asset_url("logo")
        wide_logo_uri = self._asset_url("wide_logo")
        hero_uri = self._asset_url("hero")
        additional_image_uri = self._asset_url("additional_image")

        if logo_uri:
            event_class["logo"] = google_image(logo_uri, "Event logo")
        if wide_logo_uri:
            wide_logo = google_image(wide_logo_uri, "Event logo")
            event_class["wideLogo"] = wide_logo
            # Google requires the regular logo whenever wideLogo is present. Reuse
            # the uploaded wide artwork as a safe fallback instead of failing the
            # ticket request; administrators can upload a square logo for best results.
            if not logo_uri:
                event_class["logo"] = wide_logo
        if hero_uri:
            event_class["heroImage"] = google_image(hero_uri, "Event artwork")
        if additional_image_uri:
            event_class["imageModulesData"] = [
                {
                    "id": "event-artwork",
                    "mainImage": google_image(
                        additional_image_uri, "Additional event artwork"
                    ),
                }
            ]

    def _payloads(self, position: OrderPosition, issuer_id: str):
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
            "eventId": class_suffix[:64],
            "dateTime": {
                "start": start.astimezone(tz).isoformat(),
            },
        }
        event_object = {
            "id": object_id,
            "classId": class_id,
            "state": "ACTIVE",
            "barcode": {
                "type": "QR_CODE",
                "value": position.secret,
            },
            "ticketNumber": f"{order.code}-{position.positionid}",
            "ticketType": localized(ticket_type[:80]),
            "reservationInfo": {"confirmationCode": order.code},
            "validTimeInterval": {
                "start": {"date": start.astimezone(tz).isoformat()},
            },
        }

        if end:
            end_iso = end.astimezone(tz).isoformat()
            event_class["dateTime"]["end"] = end_iso
            event_object["validTimeInterval"]["end"] = {"date": end_iso}
        if getattr(ev, "date_admission", None):
            event_class["dateTime"]["doorsOpen"] = ev.date_admission.astimezone(
                tz
            ).isoformat()

        location = str(ev.location).strip()[:200]
        venue_name = str(self.settings.get("venue_name") or location).strip()[:80]
        if location and venue_name:
            event_class["venue"] = {
                "name": localized(venue_name),
                "address": localized(location),
            }

        color = self.settings.get("bg_color")
        if color:
            event_class["hexBackgroundColor"] = color

        self._apply_artwork(event_class)

        fine_print = str(self.settings.get("fine_print") or "").strip()
        if fine_print:
            event_class["finePrint"] = localized(fine_print[:3000])

        website_url = str(self.settings.get("website_url") or "").strip()
        if website_url:
            event_class["linksModuleData"] = {
                "uris": [
                    {
                        "id": "event-website",
                        "uri": website_url,
                        "description": str(
                            self.settings.get("website_label") or _("Event website")
                        )[:30],
                    }
                ]
            }

        if position.attendee_name:
            event_object["ticketHolderName"] = position.attendee_name[:120]

        if ev.seating_plan_id is not None:
            seat = get_seat(position)
            if seat:
                event_object["seatInfo"] = {"seat": localized(str(seat))}

        return event_class, event_object

    def _signed_token(self, credentials, object_id: str) -> str:
        claims = {
            "iss": credentials.service_account_email,
            "aud": "google",
            "typ": "savetowallet",
            "iat": int(time.time()),
            "origins": [],
            "payload": {
                "eventTicketObjects": [{"id": object_id}],
            },
        }
        token = jwt.encode(credentials.signer, claims)
        return token.decode("utf-8") if isinstance(token, bytes) else token

    def generate(self, position: OrderPosition) -> Tuple[str, str, str]:
        credentials, issuer_id = self._credentials()
        event_class, event_object = self._payloads(position, issuer_id)
        self._sync_api(credentials, event_class, event_object)
        token = self._signed_token(credentials, event_object["id"])
        return "google-wallet.url", "text/uri-list", SAVE_URL.format(token)
