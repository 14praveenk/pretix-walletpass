pretix-walletpass
=================

Modern Apple Wallet and Google Wallet event tickets for `pretix`_. This project
is a fork of `pretix-passbook`_ and keeps a completely separate Python package,
Django app, pretix plugin entry point, output identifiers, static namespace, and
settings namespace. You can therefore install and enable both plugins on the
same pretix instance.

Features
--------

* A redesigned Apple Wallet event ticket with a hero strip, compact information
  hierarchy, modern ``barcodes`` support, grouping, ``relevantDates``, semantic
  event metadata, Retina artwork, and an optional sharing restriction.
* A native, API-backed Google Wallet event ticket with one-click redirect to
  Google's signed save flow. Event-ticket classes and objects are created and
  updated through the Wallet REST API, and the short signed JWT references the
  synchronized ticket object.
* Per-event Google Wallet artwork and branding controls for a square logo, wide
  logo, hero image, additional full-width image, background color, fine print,
  and event website link.
* Stable per-event and per-position pass identifiers, QR codes compatible with
  pretix check-in, seating, attendee, venue, schedule, and order details.
* Short Google save links that only contain the API-managed object ID and remain
  safely below Google's 1,800-character signed-JWT guidance.

Installation
------------

Install this project in the same virtual environment as pretix::

    pip install git+https://github.com/14praveenk/pretix-walletpass.git
    python -m pretix rebuild
    systemctl restart pretix-web pretix-worker

The original plugin may remain installed as ``pretix-passbook``. This package is
published as ``pretix-walletpass`` and registers as ``pretix_walletpass``.
When the new Apple fields are blank, the plugin can read the original Passbook
certificate settings, so existing instances do not need to duplicate secrets.

After installing, enable **Wallet Passes** in the event's Plugins page. Then
enable **Modern Apple Wallet** and/or **Google Wallet** under ticket download
formats.

Apple Wallet configuration
--------------------------

In the global pretix settings, configure:

* Apple Wallet team ID
* Apple Wallet pass type ID
* Pass certificate, private key, and current Apple WWDR CA certificate
* Optional private-key password

In the event ticket-output settings, upload a logo, icon, and optional wide hero
strip. Choose brand, text, and label colors with sufficient contrast. The plugin
automatically includes 2x/3x artwork unless you elect to upload pre-scaled files.

Google Wallet configuration
---------------------------

1. Create or select a Google Wallet issuer in the Google Wallet Business Console.
2. Create a Google Cloud service account and authorize its email in the issuer.
3. Paste the numeric issuer ID and complete service-account JSON key into the
   global pretix settings.
4. Enable Google Wallet for the event and optionally choose an issuer label,
   venue label, background color, square or wide logo, hero artwork, an additional
   details image, fine print, and an event website link. When a wide logo is
   provided without a square logo, it is also used as the required logo fallback.

The plugin synchronizes the complete class and ticket object before returning the
Add to Google Wallet link. Replacing or clearing an event-level design setting is
therefore reflected in Google Wallet the next time a ticket link is generated,
including passes that users have already saved. Uploaded artwork must be publicly
available through the instance's HTTPS media URL so Google can fetch it.

For compatibility with the older ``pretix-wallets`` plugin, an existing
``wallet_key_file`` and per-event issuer ID are used as read-only fallbacks when
the new namespaced settings are blank.

Google issuer accounts in demo mode can only issue passes to configured test
users. Request publishing access in the Google Wallet Business Console before
production use.

Development
-----------

Install the project in a pretix development environment::

    pip install -e .
    make

Run the focused unit tests with ``pytest`` and build a wheel with
``python -m build``.

License and attribution
-----------------------

Copyright 2016 Tobias 'rixx' Kunze and Raphael Michel.
Modifications copyright 2026 Praveen.

Released under the Apache License 2.0. See ``LICENSE``. This fork retains the
upstream attribution and history.

.. _pretix: https://github.com/pretix/pretix
.. _pretix-passbook: https://github.com/pretix/pretix-passbook
