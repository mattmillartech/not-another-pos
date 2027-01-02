# Not Another POS: design

Status: early implementation, not ready for real selling yet. The screens can be tried in demo mode with made-up products, and a trial mode saves sales in an encrypted database (see [README.md](../README.md) and [docs/RUNBOOK.md](RUNBOOK.md)).

## Goals

- Fast to sell with, on a touch screen as small as 1024x768.
- Fast to change a product or a price: one tap and a passcode from the sales screen, make the change, and return. The clerk stays signed in.
- Usable with no network, and with or without barcodes, a scale or a printer.
- Nothing specific to one shop or region is built in. It is set up in the settings.

## Features

- Groups: products that share one tile on Sell, such as sizes or other variations, each with its own price.
- Custom amounts: ring up a one-off amount on the sales screen as an immutable checkout line with an optional label and tax choice, without adding or editing a catalogue product. Each one needs the admin passcode unless the owner switches that off in the settings, and is at most $1,000.00.
- Products can be added and changed from a CSV file, and exported to one. A preview shows every change first, and a file is saved whole or not at all.
- Optional stock counts per product or size: they fall with each sale, and are received and corrected in admin.
- Sales tax set for the whole till (on or off, rates, default, included in prices or added) and per item.
- Optional rounding of cash to the smallest coin in use.
- A product sold by piece can have a pack at its own price, or be sold in amounts with up to two decimals. Sales keep the pack they were made with.
- Items sold by piece or by weight. Weight comes from a serial scale or is typed in. A product can have a preset tare for its container, and only the net weight is charged.
- Quantities: tap to add, plus and minus buttons, or type a number, fractions included.
- Barcodes and short lookup codes per product and size. A USB scanner that types like a keyboard works. An unknown code says so, and is to offer adding the product.
- Payment methods, each tracked separately: cash, debit and credit on a standalone card terminal, invoice, and methods you define.
- Credit is an exception: the till asks each time before it starts.
- A sale, or part of one, can go on an invoice to a named customer. It is owed until the admin marks it as paid, and how. A sale is in the reports of the day it was made, and what comes in for its invoice is shown apart, so nothing is counted twice.
- A method you define is vouchers of one value, or any amount. It can pay only for products marked for it, be refunded only in the same form, or give change in cash, and vouchers have a claim sheet. Government voucher programmes are one use. A new till has none. A method can be renamed, changed or switched off: past sales keep the rules they were made with, and reports use its present name.
- Some rules cannot go together, because no refund could keep them. A method for marked products is always refunded as itself and never gives change, and vouchers that go back whole never give change. For the same reason one sale takes one voucher programme, and one method for marked products.
- Split payments, with a summary of what has been paid and what is left. Payments on an unfinished sale can be reversed with the admin passcode. Card charges must first be voided on the terminal, and every reversal is recorded.
- A sale that has taken money, or has a card payment waiting, survives a crash or a closed till with everything on it. Its own clerk, or the admin, settles it before the till sells again.
- Discounts on one line or the whole sale, allowed by an admin passcode or a separate discount code. A code for a fixed amount works once per sale. Only the admin can set a one-off price for a line.
- An unpaid basket can be held while someone else is served, and resumed later with the prices and discounts it had. It survives a restart, and stays saved after it is resumed until its sale is done.
- Refunds made against the original sale: returned items are picked with plus and minus buttons, and confirming saves the refund immediately in one step (enter any card refund amount shown on the saved screen on the standalone terminal). An admin can correct the way a saved sale was recorded as paid; for an unfinished checkout before saving, use **Reverse payment**.
- A refund gives money back first, with one limit that comes before it: a method that pays only for marked products can never be left paying for more than the marked products the customer keeps. Its vouchers go back whole, and never so many that the goods kept would be underpaid. The clerk can give one voucher fewer and the money instead, where that leaves the limit intact.
- A method limited to marked products is always refunded in its own form. Each product, and each sale line at the time of sale, has the methods that may pay for it.
- Payouts to workers and suppliers: a saved rate times a quantity, fractions included, or a typed amount, from the cash drawer or paid another way. The kinds of payee, the payees and the rates are set up in the app. A supplier's payout can receive its stock, or go with stock received before. Payouts require an admin passcode by default, with optional clerk payout limits that default to off; above-limit payouts and all reversals require an admin passcode. The history has totals per payee.
- A day is closed by counting the drawer. What was counted is the float of the next one.
- The drawer can be opened without a sale, cash taken out of it and float put in. Each one needs a reason and the admin passcode, unless the owner switches the passcode off in the settings, and is at most $10,000.00.
- Reports of sales, vouchers to claim and payouts, for a period you choose. A sales report has one row per product, category, supplier, way of paying, day or clerk and the columns you pick. A layout can be saved under a name, looked at on screen and exported to CSV. Each report adds up to what Close day counted. There is no accounting integration: the figures are entered into the books by hand.
- Control of the cash drawer.
- For trial tills, see [local web administration](web-admin.md) for experimental browser edits and the [agent connector](agent-connector.md) for catalogue proposals.

## Toolkit

Qt 6 with QML screens, and Python (PySide6) for the logic.

- Pricing, rounding, refunds and reports live in plain Python modules that do not import Qt, so they can be tested alone.
- The till's database connection stays on the screen thread. Scale, printer and drawer work, passcode hashing, CSV and report files, the search for pictures and automatic backups, which use a connection of their own, run off it.
- Linux is the first target, on Ubuntu 24.04 LTS, Arch Linux and Fedora. Windows 10 and Windows 11 are targets too.
- The main alternative considered was C# with Avalonia. It checks more at compile time, but Qt is the stronger fit for a Linux-first touch till.
- Qt Virtual Keyboard is offered under GPL-3.0, which suits this project's licence.

To prove before relying on it: a packaged build on low-end hardware, with rapid scanning, a scrolling grid of product pictures and an unplugged printer.

## Data

One encrypted SQLite database (SQLCipher), with separate tables for the catalogue, sales and settings.

Splitting these into several database files was considered. It is not proposed, for these reasons:

- In WAL mode, a transaction that spans attached databases is not atomic across the files if the computer crashes during the commit ([SQLite documentation](https://www.sqlite.org/lang_attach.html)).
- A plain settings or catalogue file could be edited by anyone who can write to it, including passcode hashes, payment rules and prices.
- One file has one schema version, one backup and one restore.

A catalogue without any sales data can be exported for sharing or for moving to another till.

Rules for the data:

- Money is stored as whole cents and weights as fixed-point numbers.
- A sale line keeps the name, category, supplier, price, unit and discount as they were at the time. A payment keeps the rules of its method as they were at the time.
- Sales are not edited. A refund is saved immediately as a new immutable record linked to the original sale. A correction of the way a sale was paid is a linked record too, and the payment it corrects cannot be changed.
- A payment reversed before its sale is finished leaves a record: checkout number, clerk, time, method, amount and who allowed it. It is written before the payment leaves the basket, and the database refuses to change or delete it.
- Each payment is saved as it is taken, and a card payment before its amount goes into the terminal. What is saved goes in the step that saves the sale or records the reversal, so it is never lost and never counted twice.
- A sale is committed under a unique checkout number before the receipt prints. A reprint never opens the drawer or records another sale.
- A no-sale, cash drop or float top-up is recorded before the drawer opens: clerk, time, amount, reason and who allowed it. The database refuses to change, delete or replace the record.
- A payout is recorded before the drawer opens, with the names and rate it was made with, the clerk and the person who allowed it (an admin, or a self-approving clerk within limits). Self-approval is off by default; under **Admin → Settings → Staff → Clerk payouts**, set limits per payout and calendar day, with optional overrides per clerk. Clerks can self-approve their own payouts to existing payees with their own passcode within both limits. A zero per-payout limit disables self-approval. A zero daily limit removes the daily cap. Reversals do not count toward the cap. An admin must approve amounts outside the limits, payouts for clerks without passcodes and all reversals. A wrong one is reversed by a linked entry. The database refuses to change, delete or replace either.
- An invoice is saved with its sale. Marking it as paid adds an entry with the way, the time and the admin who allowed it, and a wrong one is undone by a linked entry. The database refuses to change, delete or replace any of them.
- Passcodes are stored only as salted Argon2id hashes, with limits on retries.
- The database uses WAL with `synchronous=FULL`. Schema changes are numbered migrations, with a backup taken first.

## Encryption key

The till has to start without anyone typing a long key. `till.key` stores the 32-byte database key in a versioned binary envelope inside an account-only file:

- On Windows 10 and Windows 11, `till.key` is sealed to the till's Windows account with Windows DPAPI (`dpapi`). Another account or another machine cannot unseal it.
- On Linux (Ubuntu 24.04 LTS, Arch Linux and Fedora) where `systemd-creds` is available, `till.key` is sealed with `systemd-creds` (`systemd-creds`). Unprivileged kiosk accounts use `--user` (systemd 256+, binding to the user credential secret and TPM 2.0 when available) or `--with-key=tpm2` on older systemd releases when TPM 2.0 is accessible to the account; root accounts use system `host+tpm2`/`host` scope. Raw key bytes are passed only over pipes.
- Where no native sealer is available for the account (such as minimal containers, CI environments, or unprivileged Linux accounts without `--user` or TPM 2.0 access), `till.key` falls back to a versioned unsealed `raw` envelope in an account-only file and logs a warning without leaking key material. Operational sealing failures (such as timeouts) abort rather than silently downgrading protection. That protects backups and a removed copy of the database, but not a stolen whole computer.
- Legacy 32-byte plaintext `till.key` files (`legacy-raw`) continue to open and can be upgraded offline with `napos --seal-key DIR` without leaving a spare plaintext key on disk.
- `napos --health DIR` reports `key_protection` (`dpapi`, `systemd-creds`, `raw`, or `legacy-raw`) alongside `status` and `log_counts` while remaining strictly read-only, and reports `"sealed key cannot unseal; recreate till.key from recovery key"` when a sealed `till.key` cannot unseal on the host.
- A 64-hex recovery key is shown once, at setup, to be written down and kept somewhere else. On replacement hardware or after an OS credential failure, `restore_key` and `napos --restore` recreate and reseal `till.key` to the new host from that written recovery key.

The documentation says plainly what each choice protects against.

## Backups

- Verified encrypted database export (`backup()` in `src/napos/data/database.py`) is built and used before schema migrations, for the automatic backups below and for manual ones while the till is closed.
- Automatic encrypted snapshots to a folder the admin chooses, normally on removable storage: every 30 minutes while the till is on, through the night if it is left on. Old ones are rotated away, keeping the last of each day for a month.
- A warning on screen when no backup is set up or the last good one is too old.
- `napos --restore` puts one back, checking the very bytes it puts in place and keeping what was there.
- A copy kept away from the shop, by swapping sticks.
- Restoring onto another machine is tested before each release.

## Hardware

Each device sits behind its own interface, with a simulator for testing:

- Scale over a serial port. A reading that is stale, unsteady or in the wrong unit is refused.
- Receipt printer and cash drawer (ESC/POS).
- Barcode scanner as keyboard input.
- Optional customer-facing second display on an extended monitor, showing the shop name, active sale lines, live weight, and totals and change without accepting input.

Selling by weight may require an approved and inspected scale where you trade.

## Not decided

- How it is updated and releases are signed. The package formats are in [packaging](../packaging/README.md).

## Customer display

At startup the till opens a customer window on a separate, extended desktop.
Mirrored screens share a desktop, so the till skips the customer window.
