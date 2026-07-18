import json
from datetime import datetime, timezone
from types import SimpleNamespace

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
from pretix_walletpass.forms import SecretTextareaSettingsField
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


def test_google_wallet_jwt_has_event_class_and_object():
    output = object.__new__(GoogleWalletOutput)
    event_class = {"id": "123.event", "eventName": localized("Event")}
    event_object = {
        "id": "123.ticket",
        "classId": "123.event",
        "state": "ACTIVE",
    }

    token = output._signed_token(FakeCredentials(), event_class, event_object)
    claims = jwt.decode(token, verify=False)

    assert claims["typ"] == "savetowallet"
    assert claims["payload"]["eventTicketClasses"] == [event_class]
    assert claims["payload"]["eventTicketObjects"] == [event_object]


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

    event_class, event_object = output._payloads(position, "123456")

    assert event_class["id"] == "123456.pretix_3_7_event"
    assert event_class["venue"]["name"]["defaultValue"]["value"] == "Example Hall"
    assert event_object["barcode"]["value"] == "ticket-secret"
    assert event_object["ticketHolderName"] == "Ada Lovelace"
    assert event_object["hexBackgroundColor"] == "#1D4ED8"
