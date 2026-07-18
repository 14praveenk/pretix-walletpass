import re
from typing import Tuple

import tempfile
from collections import OrderedDict
from django import forms
from django.contrib.staticfiles import finders
from django.core.files import File
from django.core.files.storage import default_storage
from django.core.validators import RegexValidator
from django.utils.formats import date_format
from django.utils.translation import gettext, gettext_lazy as _  # NOQA
from pretix.base.models import OrderPosition, ItemMetaValue
from pretix.base.pdf import get_seat
from pretix.base.ticketoutput import BaseTicketOutput
from pretix.control.forms import ClearableBasenameFileInput
from pretix.multidomain.urlreverse import build_absolute_uri
from wallet.models import Alignment, Barcode, BarcodeFormat, EventTicket, Location, Pass

from pretix_walletpass.forms import PNGImageField


def _apple_rgb(value):
    if not value or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return value
    red, green, blue = (int(value[i : i + 2], 16) for i in (1, 3, 5))
    return f"rgb({red}, {green}, {blue})"


def _wallet_setting(settings, key, legacy_key, **kwargs):
    """Prefer this plugin's namespace, with a read-only upstream fallback."""
    value = settings.get(key, **kwargs)
    return value or settings.get(legacy_key, **kwargs)


def _add_event_date_header(card, event_start, timezone):
    """Use Wallet's native compact date-over-time header presentation."""
    local_start = event_start.astimezone(timezone)
    card.addHeaderField(
        "eventDate",
        local_start.isoformat(),
        date_format(local_start, "DATE_FORMAT"),
    )
    field = card.headerFields[-1]
    field.dateStyle = "PKDateStyleNone"
    field.timeStyle = "PKDateStyleShort"
    field.ignoresTimeZone = True
    field.textAlignment = Alignment.RIGHT


def _add_event_front_fields(card, event_name, event_start, timezone, has_strip):
    _add_event_date_header(card, event_start, timezone)
    if not has_strip:
        card.addPrimaryField("eventName", str(event_name), gettext("Event"))


class ModernPass(Pass):
    """Extend wallet-py3k with PassKit keys introduced after the library."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.groupingIdentifier = None
        self.relevantDates = None
        self.semantics = None
        self.sharingProhibited = False

    def json_dict(self):
        data = super().json_dict()
        if self.barcode:
            barcode = dict(self.barcode.json_dict())
            barcode.pop("altText", None)
            data["barcode"] = barcode
            data["barcodes"] = [dict(barcode)]
        if self.groupingIdentifier:
            data["groupingIdentifier"] = self.groupingIdentifier
        if self.relevantDates:
            data["relevantDates"] = self.relevantDates
        if self.semantics:
            data["semantics"] = self.semantics
        if self.sharingProhibited:
            data["sharingProhibited"] = True
        return data


class AppleWalletOutput(BaseTicketOutput):
    identifier = "modernapple"
    verbose_name = "Modern Apple Wallet"
    download_button_icon = "fa-mobile"
    download_button_text = _("Add to Apple Wallet")
    multi_download_enabled = False

    @property
    def settings_form_fields(self) -> dict:
        return OrderedDict(
            list(super().settings_form_fields.items())
            + [
                (
                    "selfscale",
                    forms.BooleanField(
                        label=_("I would like to scale the graphics myself"),
                        help_text=_(
                            "In some instances, the downscaling of graphics done by the Wallet-app is not "
                            "satisfactory. By checking this box, you can provide prescaled files in the correct "
                            "dimensions."
                            "<br><br>"
                            "If you choose to do so, please only upload your pictures in the regular display size "
                            "and not the increased retina size."
                        ),
                        required=False,
                    ),
                ),
                (
                    "icon",
                    PNGImageField(
                        label=_("Event icon"),
                        help_text="%s %s"
                        % (
                            _("Display size is {} x {} pixels.").format(29, 29),
                            _(
                                "We suggest an upload size of {} x {} pixels to support retina displays."
                            ).format(87, 87),
                        ),
                        required=False,
                    ),
                ),
                (
                    "icon2x",
                    PNGImageField(
                        label=_("Event icon for Retina {}x displays").format(2),
                        help_text=_("Display size is {} x {} pixels.").format(58, 58),
                        widget=ClearableBasenameFileInput(
                            attrs={
                                "data-display-dependency": "#id_ticketoutput_modernapple_selfscale",
                            }
                        ),
                        required=False,
                    ),
                ),
                (
                    "icon3x",
                    PNGImageField(
                        label=_("Event icon for Retina {}x displays").format(3),
                        help_text=_("Display size is {} x {} pixels.").format(87, 87),
                        widget=ClearableBasenameFileInput(
                            attrs={
                                "data-display-dependency": "#id_ticketoutput_modernapple_selfscale",
                            }
                        ),
                        required=False,
                    ),
                ),
                (
                    "logo",
                    PNGImageField(
                        label=_("Event logo"),
                        help_text="%s %s"
                        % (
                            _("Display size is {} x {} pixels.").format(160, 50),
                            _(
                                "We suggest an upload size of {} x {} pixels to support retina displays."
                            ).format(480, 150),
                        ),
                        required=False,
                    ),
                ),
                (
                    "logo2x",
                    PNGImageField(
                        label=_("Event logo for Retina {}x displays").format(2),
                        help_text=_("Display size is {} x {} pixels.").format(320, 100),
                        widget=ClearableBasenameFileInput(
                            attrs={
                                "data-display-dependency": "#id_ticketoutput_modernapple_selfscale",
                            }
                        ),
                        required=False,
                    ),
                ),
                (
                    "logo3x",
                    PNGImageField(
                        label=_("Event logo for Retina {}x displays").format(3),
                        help_text=_("Display size is {} x {} pixels.").format(480, 150),
                        widget=ClearableBasenameFileInput(
                            attrs={
                                "data-display-dependency": "#id_ticketoutput_modernapple_selfscale",
                            }
                        ),
                        required=False,
                    ),
                ),
                (
                    "strip",
                    PNGImageField(
                        label=_("Event hero strip"),
                        help_text="%s %s"
                        % (
                            _("Display size is {} x {} pixels.").format(375, 98),
                            _(
                                "Use a wide, high-contrast image. We suggest {} x {} pixels "
                                "to support Retina displays."
                            ).format(1125, 294),
                        ),
                        required=False,
                    ),
                ),
                (
                    "strip2x",
                    PNGImageField(
                        label=_("Event hero strip for Retina {}x displays").format(
                            2
                        ),
                        help_text=_("Display size is {} x {} pixels.").format(750, 196),
                        widget=ClearableBasenameFileInput(
                            attrs={
                                "data-display-dependency": "#id_ticketoutput_modernapple_selfscale",
                            }
                        ),
                        required=False,
                    ),
                ),
                (
                    "strip3x",
                    PNGImageField(
                        label=_("Event hero strip for Retina {}x displays").format(
                            3
                        ),
                        help_text=_("Display size is {} x {} pixels.").format(1125, 294),
                        widget=ClearableBasenameFileInput(
                            attrs={
                                "data-display-dependency": "#id_ticketoutput_modernapple_selfscale",
                            }
                        ),
                        required=False,
                    ),
                ),
                (
                    "bg_color",
                    forms.CharField(
                        label=_("Background color"),
                        help_text=_("Use a brand color with strong text contrast."),
                        validators=[
                            RegexValidator(
                                regex="^#[0-9a-fA-F]{6}$",
                                message=_(
                                    "Please enter the hexadecimal code of a color, e.g. #990000."
                                ),
                            ),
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
                    "fg_color",
                    forms.CharField(
                        label=_("Text color"),
                        help_text=_("Color used for the main values on the pass."),
                        validators=[
                            RegexValidator(
                                regex="^#[0-9a-fA-F]{6}$",
                                message=_(
                                    "Please enter the hexadecimal code of a color, e.g. #990000."
                                ),
                            ),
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
                    "label_color",
                    forms.CharField(
                        label=_("Label color"),
                        validators=[
                            RegexValidator(
                                regex="^#[0-9a-fA-F]{6}$",
                                message=_(
                                    "Please enter the hexadecimal code of a color, e.g. #990000."
                                ),
                            ),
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
                    "latitude",
                    forms.FloatField(
                        label=_("Event location (latitude)"),
                        help_text=_("Will be taken from event settings by default."),
                        required=False,
                    ),
                ),
                (
                    "longitude",
                    forms.FloatField(
                        label=_("Event location (longitude)"),
                        help_text=_("Will be taken from event settings by default."),
                        required=False,
                    ),
                ),
                (
                    "sharing_prohibited",
                    forms.BooleanField(
                        label=_("Hide Apple's pass sharing button"),
                        help_text=_(
                            "This discourages casual sharing but does not prevent screenshots."
                        ),
                        required=False,
                    ),
                ),
            ]
        )

    def generate_pass(self, order_position: OrderPosition):
        order = order_position.order
        ev = order_position.subevent or order.event
        tz = order.event.timezone

        card = EventTicket()
        logo_file = self.event.settings.get("ticketoutput_modernapple_logo")
        strip_file = self.event.settings.get("ticketoutput_modernapple_strip")
        logo_text = None if logo_file else str(order.event.organizer)

        program_times = list(order_position.item.program_times.all())
        event_start = (
            min(pt.start for pt in program_times)
            if program_times
            else order_position.valid_from or ev.date_from
        )
        event_end = (
            max(pt.end for pt in program_times)
            if program_times
            else order_position.valid_until or ev.date_to
        )

        _add_event_front_fields(card, ev.name, event_start, tz, bool(strip_file))

        ticket = str(order_position.item.name)
        if order_position.variation:
            ticket += " - " + str(order_position.variation)

        card.addSecondaryField("ticket", ticket, gettext("Ticket"))

        if ev.seating_plan_id is not None:
            seat = get_seat(order_position)
            if seat:
                card.addAuxiliaryField("seat", str(seat), gettext("Seat"))
            else:
                card.addAuxiliaryField(
                    "seat", gettext("General admission"), gettext("Seat")
                )
        elif order_position.attendee_name:
            card.addAuxiliaryField(
                "name", order_position.attendee_name, gettext("Attendee")
            )

        if str(ev.location):
            card.addAuxiliaryField("venue", str(ev.location), gettext("Venue"))

        if ev.date_admission:
            card.addBackField(
                "doorsAdmission",
                date_format(ev.date_admission.astimezone(tz), "SHORT_DATETIME_FORMAT"),
                gettext("Admission time"),
            )

        if strip_file:
            card.addBackField("eventName", str(ev.name), gettext("Event"))

        card.addBackField(
            "starts",
            date_format(event_start.astimezone(tz), "SHORT_DATETIME_FORMAT"),
            gettext("Starts"),
        )
        if event_end:
            card.addBackField(
                "ends",
                date_format(event_end.astimezone(tz), "SHORT_DATETIME_FORMAT"),
                gettext("Ends"),
            )

        if order_position.attendee_name:
            card.addBackField(
                "name", order_position.attendee_name, gettext("Attendee name")
            )

        if order.email:
            card.addBackField("email", order.email, gettext("Ordered by"))
        card.addBackField("organizer", str(order.event.organizer), gettext("Organizer"))
        if order.event.settings.contact_mail:
            card.addBackField(
                "organizerContact",
                order.event.settings.contact_mail,
                gettext("Organizer contact"),
            )
        card.addBackField("orderCode", order.code, gettext("Order code"))
        card.addBackField(
            "purchaseDate",
            date_format(order.datetime.astimezone(tz), "SHORT_DATETIME_FORMAT"),
            gettext("Purchase date"),
        )

        if order_position.subevent:
            card.addBackField(
                "website",
                build_absolute_uri(
                    order.event,
                    "presale:event.index",
                    {"subevent": order_position.subevent.pk},
                ),
                gettext("Website"),
            )
        else:
            card.addBackField(
                "website",
                build_absolute_uri(order.event, "presale:event.index"),
                gettext("Website"),
            )

        try:
            backfieldprop = order_position.item.meta_data.get("pretix_walletpass_backfield")

            if backfieldprop:
                card.addBackField(
                    "metabackfield",
                    backfieldprop,
                    gettext("Additional information")
                )
        except ItemMetaValue.DoesNotExist:
            pass

        passfile = ModernPass(
            card,
            passTypeIdentifier=_wallet_setting(
                order.event.settings,
                "walletpass_apple_pass_type_id",
                "passbook_pass_type_id",
            ),
            organizationName=str(ev.name),
            teamIdentifier=_wallet_setting(
                order.event.settings,
                "walletpass_apple_team_id",
                "passbook_team_id",
            ),
        )

        passfile.serialNumber = "%s-%s-%s-%d" % (
            order.event.organizer.slug,
            order.event.slug,
            order.code,
            order_position.pk,
        )

        passfile.description = gettext("Ticket for {event} ({product})").format(
            event=ev.name, product=ticket
        )
        passfile.barcode = Barcode(
            message=order_position.secret, format=BarcodeFormat.QR
        )
        start_iso = event_start.astimezone(tz).isoformat()
        end_iso = event_end.astimezone(tz).isoformat() if event_end else None
        passfile.relevantDate = start_iso  # Backwards compatibility for older iOS.
        passfile.relevantDates = (
            [{"startDate": start_iso, "endDate": end_iso}]
            if end_iso
            else [{"date": start_iso}]
        )
        if end_iso:
            # wallet-py3k retains this misspelled attribute name internally.
            passfile.exprirationDate = end_iso

        passfile.groupingIdentifier = "{}-{}-{}".format(
            order.event.organizer.slug, order.event.slug, ev.pk
        )
        passfile.sharingProhibited = self.settings.get(
            "sharing_prohibited", as_type=bool
        )
        passfile.suppressStripShine = True

        latitude = self.settings.get("latitude")
        longitude = self.settings.get("longitude")
        if latitude is None:
            latitude = getattr(ev, "geo_lat", None)
        if longitude is None:
            longitude = getattr(ev, "geo_lon", None)
        if latitude is not None and longitude is not None:
            passfile.locations = [Location(latitude, longitude)]

        semantics = {
            "eventName": str(ev.name),
            "eventStartDate": start_iso,
            "admissionLevel": ticket,
        }
        if end_iso:
            semantics["eventEndDate"] = end_iso
        if order_position.attendee_name:
            semantics["attendeeName"] = order_position.attendee_name
        if str(ev.location):
            semantics["venueName"] = str(ev.location)
        if latitude is not None and longitude is not None:
            semantics["venueLocation"] = {
                "latitude": float(latitude),
                "longitude": float(longitude),
            }
        passfile.semantics = semantics

        icon_file = self.event.settings.get("ticketoutput_modernapple_icon")
        if icon_file:
            passfile.addFile("icon.png", default_storage.open(icon_file.name, "rb"))
        else:
            passfile.addFile(
                "icon.png", open(finders.find("pretix_walletpass/icon.png"), "rb")
            )

        if logo_file:
            passfile.addFile("logo.png", default_storage.open(logo_file.name, "rb"))
        else:
            passfile.addFile(
                "logo.png", open(finders.find("pretix_walletpass/logo.png"), "rb")
            )
        passfile.logoText = logo_text

        if strip_file:
            passfile.addFile("strip.png", default_storage.open(strip_file.name, "rb"))

        if self.event.settings.get("ticketoutput_modernapple_selfscale"):
            icon2x_file = self.event.settings.get("ticketoutput_modernapple_icon2x")
            if icon2x_file:
                passfile.addFile(
                    "icon@2x.png", default_storage.open(icon2x_file.name, "rb")
                )

            icon3x_file = self.event.settings.get("ticketoutput_modernapple_icon3x")
            if icon3x_file:
                passfile.addFile(
                    "icon@3x.png", default_storage.open(icon3x_file.name, "rb")
                )

            logo2x_file = self.event.settings.get("ticketoutput_modernapple_logo2x")
            if logo2x_file:
                passfile.addFile(
                    "logo@2x.png", default_storage.open(logo2x_file.name, "rb")
                )

            logo3x_file = self.event.settings.get("ticketoutput_modernapple_logo3x")
            if logo3x_file:
                passfile.addFile(
                    "logo@3x.png", default_storage.open(logo3x_file.name, "rb")
                )

            strip2x_file = self.event.settings.get("ticketoutput_modernapple_strip2x")
            if strip2x_file:
                passfile.addFile(
                    "strip@2x.png", default_storage.open(strip2x_file.name, "rb")
                )

            strip3x_file = self.event.settings.get("ticketoutput_modernapple_strip3x")
            if strip3x_file:
                passfile.addFile(
                    "strip@3x.png", default_storage.open(strip3x_file.name, "rb")
                )
        try:
            thumnailprop = order_position.item.meta_data.get("pretix_walletpass_thumbnail")

            if (
                not strip_file
                and thumnailprop
                and re.match(r"(\d+/)?pub/", thumnailprop)
            ):
                passfile.addFile(
                    "thumbnail.png", default_storage.open(thumnailprop, "rb")
                )
        except ItemMetaValue.DoesNotExist:
            pass

        passfile.backgroundColor = _apple_rgb(self.settings.get("bg_color"))
        passfile.foregroundColor = _apple_rgb(self.settings.get("fg_color"))
        passfile.labelColor = _apple_rgb(self.settings.get("label_color"))
        return passfile

    def generate(self, order_position: OrderPosition) -> Tuple[str, str, str]:
        order = order_position.order
        passfile = self.generate_pass(order_position)
        filename = "{}-{}.pkpass".format(order.event.slug, order.code)

        with (
            tempfile.NamedTemporaryFile("w", encoding="utf-8") as keyfile,
            tempfile.NamedTemporaryFile("wb") as certfile,  # , encoding="utf-8"
            tempfile.NamedTemporaryFile("wb") as cafile,  # , encoding="utf-8"
        ):
            certfile.write(
                _wallet_setting(
                    order.event.settings,
                    "walletpass_apple_certificate_file",
                    "passbook_certificate_file",
                    as_type=File,
                    binary_file=True,
                ).read()
            )
            certfile.flush()

            cafile.write(
                _wallet_setting(
                    order.event.settings,
                    "walletpass_apple_wwdr_certificate_file",
                    "passbook_wwdr_certificate_file",
                    as_type=File,
                    binary_file=True,
                ).read()
            )
            cafile.flush()

            keyfile.write(
                _wallet_setting(
                    order.event.settings,
                    "walletpass_apple_key",
                    "passbook_key",
                )
            )
            keyfile.flush()
            _pass = passfile.create(
                certfile.name,
                keyfile.name,
                cafile.name,
                _wallet_setting(
                    order.event.settings,
                    "walletpass_apple_key_password",
                    "passbook_key_password",
                )
                or "",
            )

        _pass.seek(0)
        return filename, "application/vnd.apple.pkpass", _pass.read()
