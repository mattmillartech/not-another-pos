# Not Another POS

![Not Another POS: a market stall with a smiling strawberry soft-serve mascot on the till, highlighting web administration, agent-assisted edits, customer display and sales by weight.](docs/art/napos-hero.svg)

A source-available, offline-first point of sale for small shops and market stalls.

- Runs as a native desktop application on a touch screen. It is not a web app.
- Works with no network connection.
- Sells by item or by weight, with sizes, typed or stepped quantities and fractions.
- Tracks each way of paying separately, including payment methods you define yourself.
- Barcodes are supported and optional.
- Optional customer-facing second display on an extended monitor.

## Status

Early, and not ready for real selling yet. The screens can be tried with made-up products, and a trial mode saves sales in an encrypted database. See [the design](docs/design.md), [the screens](docs/UI.md) and [the runbook](docs/RUNBOOK.md).

## Try the screens

Ubuntu 24.04 LTS, Arch Linux and Fedora are the Linux targets, and Windows 10 and 11 are targets too. The tests run on each Linux and on Windows Server 2025, which stands in for Windows 10 and 11. The screens need a few system libraries:

    sudo apt-get install libegl1 libgl1 libxkbcommon0 libxkbcommon-x11-0 libfontconfig1 fonts-dejavu-core libdbus-1-3 libglib2.0-0t64 libgssapi-krb5-2 libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 libxcb-util1 libwayland-client0 libwayland-cursor0 libwayland-egl1    # Ubuntu
    sudo pacman -S --needed libglvnd libxkbcommon libxkbcommon-x11 fontconfig ttf-dejavu dbus glib2 krb5 libxcb xcb-util xcb-util-cursor xcb-util-image xcb-util-keysyms xcb-util-renderutil xcb-util-wm wayland                                                                     # Arch
    sudo dnf install libglvnd-egl libglvnd-glx libxkbcommon libxkbcommon-x11 fontconfig dejavu-sans-mono-fonts dbus-libs glib2 krb5-libs libxcb xcb-util xcb-util-cursor xcb-util-image xcb-util-keysyms xcb-util-renderutil xcb-util-wm libwayland-client libwayland-cursor libwayland-egl           # Fedora

With [uv](https://docs.astral.sh/uv/) installed:

    uv run napos --demo          # nothing is saved
    uv run napos --trial DIR     # sales are saved, encrypted, in DIR

Both use made-up products. The demo's admin passcode is 1234 and its discount code is 555 (10% off); a new trial asks you to choose a 4 to 8 digit admin passcode on its first-start setup screen and starts with no discount codes. Refunds are under Admin, then Sales & refunds. Invoices to customers are paid under Admin, then Invoices. Cashiers and their passcodes are managed under Admin, Settings, Staff. Vouchers and other ways of paying are set up under Admin, then Settings, then Other payment methods: the demo has a made-up one and a trial has none. The shop's name, the receipt's header and footer, cash rounding and a test receipt are under Admin, Settings, Shop & receipts. A trial uses the printer, cash drawer and scale chosen under Admin, Settings, Printer, drawer and scale. On Linux the device list also shows stable udev links. Reopen the device screen after connecting a device. Payouts to workers and suppliers are under Admin, then Payouts. Sales reports, the voucher claim sheet, payout reports, past day closes with their Z reports, and Close day are under Admin, then Reports, in the demo and in a trial alike. The pictures in [docs/screens](docs/screens) are of the demo; the first and numbers 39, 70, 76 and 77 are of a trial. `uv run --locked python scripts/screenshots.py` makes them all again.

Clerks can apply percentage discounts within the till's staff limit, which starts at 10%. Change it in Admin → Settings. In Admin → Products, add pictures from Pictures or a USB drive. An encrypted backup includes the saved pictures. To move pictures with the catalogue CSV, copy its accompanying picture folder too.

`napos --trial DIR` creates both `till.db` and `till.key` in `DIR`. Never copy `till.key` into database backups. The till limits both files to its own account, and `DIR` too when it was new or empty; a folder already in use keeps its permissions. Only one till can have `DIR` open at a time. On Windows 10 and Windows 11 the system and administrators keep access, and `DIR` still belongs inside the user's private profile folder. A disk that cannot hold permissions, such as a FAT USB stick, is refused for a new `till.key` but works for backups, which are encrypted.

The first start of a trial shows a 64-digit recovery key on its setup screen. Write it down, store it away from the till, set the shop's name and cash rounding if you wish, and choose the admin passcode. The key is shown again at each start until you have said it is written down and chosen the passcode, and never after that. A till that was upgraded with no admin passcode goes through the same setup. It is not printed or logged. If `till.key` is lost, see [docs/RUNBOOK.md](docs/RUNBOOK.md#recovering-a-missing-tillkey) for recovery steps.

Choose a folder, best on a USB stick, under Admin, Settings, Backups and a trial keeps encrypted copies there. `napos --restore BACKUP.db --trial DIR` puts one back into a closed till. The runbook gives [the command for each kind of install](docs/RUNBOOK.md#putting-a-backup-back).

## Licence

Starting with version **`0.0.2`**, Not Another POS is **source-available, not open source**, under the unmodified **Business Source License 1.1 (`BUSL-1.1`)** (Licensor: **Matt Millar, carrying on business as Matt Millar Technology Solutions**). Each `BUSL-1.1` version automatically converts to **`GPL-3.0-or-later`** on its version-specific fixed **Change Date** (at most four years from its first public distribution, never rolling). See [LICENSE](LICENSE) and the version-specific [Change Date ledger](CHANGE_DATES.md).

- **Community production-use grant (up to 2 active sales tills):** Free self-managed production use for up to **two (2) active sales tills** in total per business group (including entities under common control). Customer-facing displays, read-only administration or reporting views, inactive standby/backup terminals, and isolated development, test, or demo environments do not count as active sales tills.
- **Commercial / OEM preinstallation & hardware bundles:** Production use above two active sales tills requires commercial production rights. Where Not Another POS is supplied as part of a commercial preinstallation or hardware bundle for customers, the free two-till production grant applies to the supplied installation only if the supplier has arranged commercial production rights from the Licensor covering that customer's installation; independently installed copies otherwise qualify under the two-till allowance.
- **Standard BUSL-1.1 rights & offline-first guarantee:** Standard `BUSL-1.1` rights to copy, modify, create derivative works, redistribute source or binaries, and perform non-production use are untouched, and no fee is imposed merely for copying or redistribution. Not Another POS is offline-first with **no checkout lockout and no customer data lockout** — your encrypted database, backups, and exports remain under your control.
- **Legacy `0.0.1` GPL-3.0-or-later rights:** Version `0.0.1` and all prior commits remain permanently under `GPL-3.0-or-later` with no retroactive relicensing.
- **Third-party components & notices:** Bundled third-party components remain under their own independent licences — including the Inter font ([src/napos/ui/fonts/LICENSE.txt](src/napos/ui/fonts/LICENSE.txt)) and JetBrains Mono for receipt previews ([src/napos/ui/fonts/OFL-JetBrainsMono.txt](src/napos/ui/fonts/OFL-JetBrainsMono.txt)) under the SIL Open Font License 1.1, and the allowlisted dynamically linked Qt 6 / PySide6 / Shiboken6 runtime under `LGPL-3.0-only` (see [packaging/THIRD_PARTY_COMPLIANCE.md](packaging/THIRD_PARTY_COMPLIANCE.md) for SBOM, third-party notices, relinking instructions, and corresponding source).

## Agent connector

Administrators can share the catalogue with an MCP client and review proposed pictures,
product changes and new products. See the [agent connector setup](docs/agent-connector.md).

## Local web administration

Trial tills also include an experimental, opt-in local browser editor for product names,
prices, shop name and receipt footer. See [local web administration](docs/web-admin.md).

## Customer display

An optional customer-facing second display opens automatically on an extended monitor.
Connect the monitor before opening the till and choose **Extend** in display settings.
See [the customer's screen](docs/UI.md#the-customers-screen) for what it shows and the [display checklist](docs/RUNBOOK.md#customer-display) for setup and troubleshooting.
