import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from django.test import override_settings
from django.utils.formats import date_format
from google.auth import jwt
from pretix.base.forms import SECRET_REDACTED, SecretKeySettingsField
from wallet.models import Barcode, BarcodeFormat, EventTicket

from pretix_walletpass.apple import (
    ModernPass,
    _add_event_date_header,
    _add_event_front_fields,
    _apple_rgb,
    _wallet_setting,
)
from pretix_walletpass.forms import PNGImageField, SecretTextareaSettingsField
from pretix_walletpass.google import GoogleWalletOutput, identifier_part, localized
from pretix_walletpass.signals import register_wallet_settings


class FakeSigner:
    key_id = "test-key"

    def sign(self, message):
        return b"test-signature"


class FakeCredentials:
    service_account_email = "wallet@example.iam.gserviceaccount.com"
    signer = FakeSigner()


def test_sensitive_global_settings_are_masked_and_persisted_as_secrets():
    fields = register_wallet_settings(sender=None)

    assert isinstance(fields["walletpass_apple_key"], SecretKeySettingsField)
    assert isinstance(
        fields["walletpass_apple_key_password"], SecretKeySettingsField
    )
    assert isinstance(
        fields["walletpass_google_service_account"], SecretKeySettingsField
    )
    assert isinstance(
        fields["walletpass_google_service_account"],
        SecretTextareaSettingsField,
    )

    field = fields["walletpass_google_service_account"]
    assert SECRET_REDACTED in field.widget.render("service_account", '{"secret": true}')
    assert field.has_changed('{"secret": true}', SECRET_REDACTED) is False
    field.run_validators(SECRET_REDACTED)


def test_apple_event_date_uses_native_compact_header_formatting():
    ticket = EventTicket()
    starts = datetime(2026, 8, 15, 16, tzinfo=timezone.utc)

    _add_event_date_header(ticket, starts, timezone.utc)

    field = ticket.json_dict()["headerFields"][0]
    assert field["value"] == "2026-08-15T16:00:00+00:00"
    assert field["label"] == date_format(starts, "DATE_FORMAT")
    assert field["dateStyle"] == "PKDateStyleNone"
    assert field["timeStyle"] == "PKDateStyleShort"
    assert field["ignoresTimeZone"] is True
    assert field["textAlignment"] == "PKTextAlignmentRight"


def test_apple_hero_strip_layout_has_no_primary_text_overlay():
    ticket = EventTicket()
    starts = datetime(2026, 8, 15, 16, tzinfo=timezone.utc)

    _add_event_front_fields(ticket, "Example Event", starts, timezone.utc, True)

    assert ticket.json_dict().get("primaryFields") is None


def test_apple_layout_keeps_event_name_without_hero_strip():
    ticket = EventTicket()
    starts = datetime(2026, 8, 15, 16, tzinfo=timezone.utc)

    _add_event_front_fields(ticket, "Example Event", starts, timezone.utc, False)

    assert ticket.json_dict()["primaryFields"][0]["value"] == "Example Event"


def test_modern_apple_json_contains_current_and_legacy_keys():
    ticket = EventTicket()
    ticket.addPrimaryField("event", "Example Event", "Event")
    passfile = ModernPass(
        ticket,
        passTypeIdentifier="pass.example.event",
        organizationName="Example",
        teamIdentifier="TEAM123",
    )
    passfile.serialNumber = "ticket-1"
    passfile.description = "Example ticket"
    passfile.barcode = Barcode("secret", format=BarcodeFormat.QR)
    passfile.relevantDate = "2026-07-18T18:00:00+00:00"
    passfile.relevantDates = [{"date": "2026-07-18T18:00:00+00:00"}]
    passfile.groupingIdentifier = "event-1"
    passfile.semantics = {
        "eventName": "Example Event",
        "eventStartDate": "2026-07-18T18:00:00+00:00",
    }

    data = passfile.json_dict()

    assert data["barcode"]["format"] == "PKBarcodeFormatQR"
    assert data["barcodes"] == [data["barcode"]]
    assert "altText" not in data["barcode"]
    assert "altText" not in data["barcodes"][0]
    assert data["relevantDates"][0]["date"].startswith("2026-07-18")
    assert data["groupingIdentifier"] == "event-1"
    assert data["semantics"]["eventName"] == "Example Event"


def test_apple_hex_colors_are_serialized_as_passkit_rgb():
    assert _apple_rgb("#1D4ED8") == "rgb(29, 78, 216)"
    assert _apple_rgb(None) is None


def test_apple_settings_can_reuse_upstream_passbook_credentials():
    class Settings:
        def get(self, key, **kwargs):
            return {"passbook_team_id": "LEGACYTEAM"}.get(key)

    assert (
        _wallet_setting(
            Settings(), "walletpass_apple_team_id", "passbook_team_id"
        )
        == "LEGACYTEAM"
    )


def test_google_wallet_jwt_references_api_managed_object():
    output = object.__new__(GoogleWalletOutput)

    token = output._signed_token(FakeCredentials(), "123.ticket")
    claims = jwt.decode(token, verify=False)

    assert claims["typ"] == "savetowallet"
    assert "eventTicketClasses" not in claims["payload"]
    assert claims["payload"]["eventTicketObjects"] == [{"id": "123.ticket"}]


def test_google_settings_include_custom_artwork():
    output = object.__new__(GoogleWalletOutput)

    fields = output.settings_form_fields

    assert isinstance(fields["logo"], PNGImageField)
    assert isinstance(fields["wide_logo"], PNGImageField)
    assert isinstance(fields["hero"], PNGImageField)
    assert isinstance(fields["additional_image"], PNGImageField)
    assert "fine_print" in fields
    assert "website_url" in fields


@override_settings(SITE_URL="https://tickets.example.com")
def test_google_asset_url_uses_hierarkey_public_file_url():
    class Settings:
        def get(self, key, **kwargs):
            return SimpleNamespace(
                name="/var/pretix/data/media/pub/event/logo.png",
                url="/media/pub/event/logo.png",
            )

    output = object.__new__(GoogleWalletOutput)
    output.settings = Settings()

    assert (
        output._asset_url("logo")
        == "https://tickets.example.com/media/pub/event/logo.png"
    )


def test_google_wide_logo_supplies_required_regular_logo_fallback():
    output = object.__new__(GoogleWalletOutput)
    output._asset_url = lambda key: (
        "https://tickets.example.com/media/wide-logo.png"
        if key == "wide_logo"
        else None
    )
    event_class = {}

    output._apply_artwork(event_class)

    assert event_class["wideLogo"]["sourceUri"]["uri"].endswith("/wide-logo.png")
    assert event_class["logo"] == event_class["wideLogo"]


def test_google_api_upsert_inserts_missing_resource_with_full_payload():
    class Response:
        text = ""

        def __init__(self, status_code, data=None):
            self.status_code = status_code
            self.data = data or {}

        def json(self):
            return self.data

    output = object.__new__(GoogleWalletOutput)
    session = Mock()
    session.put.return_value = Response(404)
    session.post.return_value = Response(200, {"id": "123.event"})
    payload = {
        "id": "123.event",
        "issuerName": "Example",
        "reviewStatus": "UNDER_REVIEW",
    }

    result = output._upsert_resource(session, "eventTicketClass", payload)

    assert result == {"id": "123.event"}
    assert session.put.call_args.kwargs["json"] is payload
    assert session.post.call_args.kwargs["json"] is payload


def test_google_identifiers_are_api_safe():
    assert identifier_part("event / summer 2026") == "event___summer_2026"
    assert json.dumps(localized("Example"))


def test_google_event_payload_maps_pretix_ticket_data():
    class Settings:
        def get(self, key, default=None, **kwargs):
            return {
                "issuer_name": "Example Tickets",
                "venue_name": "Example Hall",
                "bg_color": "#1D4ED8",
                "fine_print": "Ticket terms",
                "website_url": "https://tickets.example.com/event",
                "website_label": "Event details",
            }.get(key, default)

    event = SimpleNamespace(
        pk=7,
        organizer_id=3,
        organizer="Example Organizer",
        timezone=timezone.utc,
    )
    occurrence = SimpleNamespace(
        pk=7,
        name="Modern Design Conference",
        date_from=datetime(2026, 7, 18, 18, tzinfo=timezone.utc),
        date_to=datetime(2026, 7, 18, 21, tzinfo=timezone.utc),
        location="1 Example Street",
        seating_plan_id=None,
        date_admission=None,
    )
    event.name = occurrence.name
    event.date_from = occurrence.date_from
    event.date_to = occurrence.date_to
    event.location = occurrence.location
    event.seating_plan_id = occurrence.seating_plan_id
    order = SimpleNamespace(event=event, code="ABCDE")
    position = SimpleNamespace(
        order=order,
        subevent=None,
        item=SimpleNamespace(
            name="General admission",
            program_times=SimpleNamespace(all=lambda: []),
        ),
        variation=None,
        valid_from=None,
        valid_until=None,
        pk=42,
        positionid=1,
        secret="ticket-secret",
        attendee_name="Ada Lovelace",
    )
    output = object.__new__(GoogleWalletOutput)
    output.settings = Settings()
    artwork = {
        "logo": "https://tickets.example.com/media/logo.png",
        "wide_logo": "https://tickets.example.com/media/wide-logo.png",
        "hero": "https://tickets.example.com/media/hero.png",
        "additional_image": "https://tickets.example.com/media/details.png",
    }
    output._asset_url = artwork.get

    event_class, event_object = output._payloads(position, "123456")

    assert event_class["id"] == "123456.pretix_3_7_event"
    assert event_class["venue"]["name"]["defaultValue"]["value"] == "Example Hall"
    assert event_object["barcode"]["value"] == "ticket-secret"
    assert "alternateText" not in event_object["barcode"]
    assert event_object["ticketHolderName"] == "Ada Lovelace"
    assert event_class["hexBackgroundColor"] == "#1D4ED8"
    assert event_class["logo"]["sourceUri"]["uri"].endswith("/logo.png")
    assert event_class["wideLogo"]["sourceUri"]["uri"].endswith("/wide-logo.png")
    assert event_class["heroImage"]["sourceUri"]["uri"].endswith("/hero.png")
    assert event_class["imageModulesData"][0]["mainImage"]["sourceUri"]["uri"].endswith(
        "/details.png"
    )
    assert event_class["finePrint"]["defaultValue"]["value"] == "Ticket terms"
    assert event_class["linksModuleData"]["uris"][0]["uri"].startswith("https://")
