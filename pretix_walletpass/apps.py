from django.apps import AppConfig
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy

from . import __version__


class WalletPassApp(AppConfig):
    name = "pretix_walletpass"
    verbose_name = "Wallet Passes"

    class PretixPluginMeta:
        name = gettext_lazy("Wallet Passes")
        author = "Praveen; based on pretix-passbook by Tobias Kunze and Raphael Michel"
        description = gettext_lazy(
            "Provides modern Apple Wallet and Google Wallet event tickets"
        )
        category = "FORMAT"
        visible = True
        featured = False
        version = __version__
        compatibility = "pretix>=2025.10.0.dev0"

    def ready(self):
        from . import signals  # NOQA

    @cached_property
    def compatibility_errors(self):
        import shutil

        errs = []
        if not shutil.which("openssl"):
            errs.append("The OpenSSL binary is not installed or not in the PATH.")
        return errs

    @cached_property
    def compatibility_warnings(self):
        errs = []
        try:
            from PIL import Image  # NOQA
        except ImportError:
            errs.append(
                "Pillow is not installed on this system, which is required for converting and scaling images."
            )
        return errs
