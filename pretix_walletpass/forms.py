import logging
import json
import re
import subprocess
import tempfile
from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.utils.translation import gettext_lazy as _
from pretix.base.forms import SECRET_REDACTED, SecretKeySettingsField
from pretix.control.forms import ClearableBasenameFileInput

logger = logging.getLogger(__name__)


class SecretTextareaWidget(forms.Textarea):
    """Textarea variant of pretix's masked settings widget."""

    def __init__(self, attrs=None):
        attrs = dict(attrs or {})
        attrs["autocomplete"] = "new-password"
        self._reflect_value = False
        super().__init__(attrs)

    def value_from_datadict(self, data, files, name):
        value = super().value_from_datadict(data, files, name)
        self._reflect_value = bool(value and value != SECRET_REDACTED)
        return value

    def get_context(self, name, value, attrs):
        if value and not self._reflect_value:
            value = SECRET_REDACTED
        return super().get_context(name, value, attrs)


class SecretTextareaSettingsField(SecretKeySettingsField):
    """A multiline secret that participates in pretix's unmask-on-save logic."""

    widget = SecretTextareaWidget


def validate_google_service_account(value: str):
    """Validate the minimum service-account fields needed to sign Wallet JWTs."""
    value = value.strip()
    if not value:
        return
    try:
        credentials = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        raise ValidationError(_("Enter a valid Google service-account JSON key."))

    missing = [
        key
        for key in ("client_email", "private_key")
        if not credentials.get(key)
    ]
    if missing:
        raise ValidationError(
            _("The Google service-account key is missing: {}.").format(
                ", ".join(missing)
            )
        )


def validate_rsa_privkey(value: str):
    value = value.strip()
    if not value:
        return
    if not re.match(r"^-----BEGIN( (RSA |ENCRYPTED )?PRIVATE KEY-----).*-----END\1$", value, re.DOTALL):
        raise ValidationError(
            _(
                "This does not look like an RSA private key in PEM format (it misses the correct begin or end signifiers)"
            ),
        )


class CertificateFileField(forms.FileField):
    widget = ClearableBasenameFileInput

    def clean(self, value, *args, **kwargs):
        value = super().clean(value, *args, **kwargs)
        if isinstance(value, UploadedFile):
            value.open("rb")
            value.seek(0)
            content = value.read()
            if (
                content.startswith(b"-----BEGIN CERTIFICATE-----")
                and b"-----BEGIN CERTIFICATE-----" in content
            ):
                return SimpleUploadedFile("cert.pem", content, "text/plain")

            openssl_cmd = [
                "openssl",
                "x509",
                "-inform",
                "DER",
                "-outform",
                "PEM",
            ]
            process = subprocess.Popen(
                openssl_cmd,
                stderr=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stdin=subprocess.PIPE,
            )
            process.stdin.write(content)
            pem, error = process.communicate()
            if process.returncode != 0:
                logger.info("Trying to convert a DER to PEM failed: {}".format(error))
                raise ValidationError(
                    _(
                        "This does not look like a X509 certificate in either PEM or DER format"
                    ),
                )

            return SimpleUploadedFile("cert.pem", pem, "text/plain")
        return value


class PNGImageField(forms.FileField):
    widget = ClearableBasenameFileInput

    def clean(self, value, *args, **kwargs):
        value = super().clean(value, *args, **kwargs)
        if isinstance(value, UploadedFile):
            try:
                from PIL import Image
            except ImportError:
                return value

            value.open("rb")
            value.seek(0)
            try:
                with (
                    Image.open(value, formats=settings.PILLOW_FORMATS_IMAGE) as im,
                    tempfile.NamedTemporaryFile("rb", suffix=".png") as tmpfile,
                ):
                    im.save(tmpfile.name)
                    tmpfile.seek(0)
                    return SimpleUploadedFile(
                        "picture.png", tmpfile.read(), "image png"
                    )
            except IOError:
                logger.exception("Could not convert image to PNG.")
                raise ValidationError(
                    _("The file you uploaded could not be converted to PNG format.")
                )

        return value
