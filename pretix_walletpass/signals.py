from collections import OrderedDict

from django import forms
from django.core.files import File
from django.core.validators import RegexValidator
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _
from pretix.base.forms import SecretKeySettingsField
from pretix.base.settings import settings_hierarkey
from pretix.base.signals import register_global_settings, register_ticket_outputs

from .forms import (
    CertificateFileField,
    SecretTextareaSettingsField,
    validate_google_service_account,
    validate_rsa_privkey,
)


@receiver(register_ticket_outputs, dispatch_uid="walletpass_output_apple")
def register_apple_wallet_output(sender, **kwargs):
    from .apple import AppleWalletOutput

    return AppleWalletOutput


@receiver(register_ticket_outputs, dispatch_uid="walletpass_output_google")
def register_google_wallet_output(sender, **kwargs):
    from .google import GoogleWalletOutput

    return GoogleWalletOutput


@receiver(register_global_settings, dispatch_uid="walletpass_global_settings")
def register_wallet_settings(sender, **kwargs):
    return OrderedDict(
        [
            (
                "walletpass_apple_team_id",
                forms.CharField(label=_("Apple Wallet team ID"), required=False),
            ),
            (
                "walletpass_apple_pass_type_id",
                forms.CharField(label=_("Apple Wallet pass type ID"), required=False),
            ),
            (
                "walletpass_apple_certificate_file",
                CertificateFileField(
                    label=_("Apple Wallet certificate file"), required=False
                ),
            ),
            (
                "walletpass_apple_wwdr_certificate_file",
                CertificateFileField(
                    label=_("Apple WWDR CA certificate"),
                    help_text=_(
                        "Download the current certificate from "
                        "https://www.apple.com/certificateauthority/AppleWWDRCAG4.cer"
                    ),
                    required=False,
                ),
            ),
            (
                "walletpass_apple_key",
                SecretTextareaSettingsField(
                    label=_("Apple Wallet private key"),
                    required=False,
                    validators=[validate_rsa_privkey],
                ),
            ),
            (
                "walletpass_apple_key_password",
                SecretKeySettingsField(
                    label=_("Apple Wallet private-key password"),
                    required=False,
                ),
            ),
            (
                "walletpass_google_issuer_id",
                forms.CharField(
                    label=_("Google Wallet issuer ID"),
                    required=False,
                    validators=[RegexValidator(regex=r"^\d+$")],
                    help_text=_("Numeric issuer ID from Google Wallet Business Console."),
                ),
            ),
            (
                "walletpass_google_service_account",
                SecretTextareaSettingsField(
                    label=_("Google service-account JSON key"),
                    required=False,
                    validators=[validate_google_service_account],
                    help_text=_(
                        "Paste the JSON key for a service account authorized in your "
                        "Google Wallet issuer account."
                    ),
                ),
            ),
        ]
    )


for key in (
    "walletpass_apple_certificate_file",
    "walletpass_apple_wwdr_certificate_file",
    "ticketoutput_modernapple_icon",
    "ticketoutput_modernapple_icon2x",
    "ticketoutput_modernapple_icon3x",
    "ticketoutput_modernapple_logo",
    "ticketoutput_modernapple_logo2x",
    "ticketoutput_modernapple_logo3x",
    "ticketoutput_modernapple_strip",
    "ticketoutput_modernapple_strip2x",
    "ticketoutput_modernapple_strip3x",
    "ticketoutput_googlewallet_logo",
    "ticketoutput_googlewallet_wide_logo",
    "ticketoutput_googlewallet_hero",
    "ticketoutput_googlewallet_additional_image",
):
    settings_hierarkey.add_default(key, None, File)
