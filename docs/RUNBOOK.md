# Not Another POS runbook

How the till is built, installed and run, following [the design](design.md). The screens are in [UI.md](UI.md). Commands and checks below are targets for the build, not all of which exist yet. Ubuntu 24.04 LTS, Arch Linux, Fedora, Windows 10 and Windows 11 are all targets. The tests run on the three Linux systems and on Windows Server 2025, so Windows 10 and 11 still need a check on a real machine. Packaging is to give a self-contained .deb, a PKGBUILD, an .rpm and a Windows installer. The first Linux trial on the till will use Ubuntu.

## Ground rules

Use invented fixtures only. Keep shop data, photographs, exports, credentials, device addresses and logs out of public history. Get the owner's approval at the time of each install, update, restore or wipe. The till must sell without a network, scanner, printer or scale. Card processing stays on a standalone terminal.

## Build and test

Under src/napos/ put pure integer pricing, tender, refunds and reporting in domain/. Put use cases and storage and device interfaces in services/. Implement them in data/ (SQLCipher, keys and migrations) and devices/ (scale, keyboard scanner, ESC/POS printer and drawer, each with a simulator). Wire them in __main__.py. Python controllers and list models in ui/ call services. QML in ui/qml/ renders state. Run database and device work off the UI thread. Route scanner input only to the active lookup field.

Start with Python 3.12, one exact PySide6 release, sqlcipher3 and argon2-cffi. Commit uv.lock. From the repo root run:

    uv sync --locked
    uv run --locked ruff check .
    uv run --locked ruff format --check .
    uv run --locked mypy src/napos
    QT_QPA_PLATFORM=offscreen uv run --locked pytest
    uv run --locked napos --demo

Optionally run `pre-commit install` to check formatting and basic file hygiene locally before committing. The demo keeps everything in memory. `napos --trial DIR` saves sales, products and tax in an encrypted database in DIR, with made-up products; device simulators are not built yet. The demo's admin passcode is 1234. A new trial asks you to choose one. Admin screens lock after two minutes without a touch, and five wrong passcodes in a row make the next try wait. On every PR run the first five steps on Ubuntu 24.04 in GitHub Actions and build the package from packaging/. Test pure rules with pytest, services with fakes, migrations and recovery with real temporary encrypted files, controllers and loaded QML with pytest-qt. Verify the packaged driver reports a cipher version, opens the fixture with the right key and rejects schema reads with a wrong key or plain SQLite. Test the packaged text keyboard and real touch separately.

## Ledger and recovery

- Use one SQLCipher database in WAL mode. Set synchronous=FULL and foreign_keys=ON on each connection. Number migrations with user_version. Verify a backup before migrating.
- Stock counting is optional per product and size. It is a ledger of movements (received, sold, returned, corrected, thrown out) and the count is their sum. Sale movements commit with the sale; cancelled or unfinished checkouts move nothing. Record an opening count when enabling or resuming tracking. Preserve history. Post a return only for the quantity explicitly restocked. Link supplier payouts to an existing receipt or create one once with the payout. Reversing payment alone leaves stock unchanged. The count may go below zero and admin shows it.
- Cash rounding is a setting (none, or a step such as 5 cents, for places that no longer use the smallest coins). Only the cash part of a payment, cash refund or cash payout is rounded, after everything else; the difference is recorded so reports balance. Apply noncash tenders first and round the final cash balance once, after discounts and tax. Keep the original tax unchanged.
- Sales tax is set for the whole till and per item. For the till: on or off (off by default), the rates, the default rate and whether shelf prices include tax. For an item: the default, no tax, or one rate. Each sale line keeps its rate and tax amount. Prices are entered either tax-included or tax-added, a setting. Save that mode too. Test both modes with discounts and partial returns. Reverse saved tax cumulatively so a full return reverses every tax cent.
- A day has an opening float. Expected drawer cash is float plus cash sales, less cash refunds and cash payouts. The counted amount and difference are recorded at close. Use actual rounded drawer movements net of change, including linked corrections and reversals. Save the ledger position with each count. Later activity requires a fresh count before final close.
- Store cents and thousandths of the named unit. Parse typed decimals exactly. Reject excess precision. Default: round the extended line price to cents, halves up. Allocate sale discounts proportionally across eligible lines, assigning spare cents by largest remainder then original line order. Base partial refunds on cumulative returned quantity against the saved net line amount, subtracting prior credits. A full return must reverse the exact cents.
- Save typed versus scale weight on each weighed line and expose it in reports. Freeze name, variant, price, unit, quantity, discounts and eligible methods per line and rules per payment. Reserve a unique checkout number before taking funds. Save pending tender attempts durably before external action. Commit the completed sale, lines, payments and receipt number atomically under that number. Enforce uniqueness. On retry look up the result first. After interruption reconcile pending attempts against terminal records or physical funds before resuming. Never automatically repeat a charge or drawer pulse.
- Print and request the configured drawer action only after commit. On printer failure show Saved and offer a marked reprint without a drawer pulse. Record refunds and payment corrections as linked entries. Keep the original immutable. Recheck remaining quantities and tender balances inside the write transaction.
- Apply restricted methods only to eligible net value. Count each cent once across overlapping methods. Track face value, applied value and forfeited excess separately. On return, find feasible whole-bill returns that leave retained restricted credit covered by eligible kept goods and the kept balance fully paid. Respect original tender limits and same-form rules. Return money first within those constraints. Offer one fewer bill only if valid and it increases money returned. Block impossible combinations for review. Test mixed tenders, overlapping eligibility, no change, repeated partial returns, changed catalogue rules, and double submission.
- Money goes back by the payment it came from: an invoice is reduced first, then each card, then cash. The clerk may give a card amount as cash. Cash is rounded on the running total for the sale, so returns made one at a time never pay out more than one return would. A refund is saved only if it still matches what the clerk confirmed.
- A backup is exported on its own connection, checked, then renamed into place.
- Store only salted Argon2id passcode hashes and limit retries. Seal the random database key to a working TPM 2.0. Otherwise use an account-only key file and explain that a stolen whole till can open the database. Never leave a spare plaintext key beside a sealed key. Print a recovery copy at setup and store separately. Log error codes without raw device input, secrets or sale contents.

## Delivery gates

1. **Sell in demo.** All money rules and tests including vouchers, invoices, discounts, corrections and refunds. Encrypted storage, product sizes, manual weights, stock counts, cash rounding and tax, split checkout and crash recovery. Try the packaged app early on low-end hardware with rapid scans, scrolling photos and an unplugged printer. Check each scan appears exactly once and touch remains responsive.
2. **Operate.** Admin and discount authorization, catalogue import from outside the repo, catalogue-only export, stock receiving and correction, settings, refunds, corrections, payouts, configurable reports, exports and claim sheets.
3. **Install.** Real peripherals, kiosk startup, backup warning, update and rollback drills. Test unplugging each device during a sale.
4. **Trial.** Shadow the incumbent with isolated records and no duplicate charges or drawer actions. Compare sales, discounts, returns, payouts and totals per tender at close. Resolve every difference and prove restore before switching.

Each gate requires passing CI, hands-on checks of its screens at 1024×768 and updated instructions. Accounting integration is out of scope. Defer the proposed local product-change interface.

## Install and operate

1. Image the existing disk and prove restoration on separate media. Check TPM availability. Install the trial OS with a dedicated unprivileged auto-login account. Install the tagged package under /opt/napos with locked dependencies and separate writable data. Use device-specific udev permissions and stable serial names. Launch in the graphical session with supervised restart. Disable suspend during trading.
2. Set the admin passcode and test recovery on another machine. In training mode check scale units and unstable readings, scanner suffix, print, drawer, sale, refund, payout and report. Verify a restart with an unresolved checkout.
3. At opening check pending payments and the last verified backup. During trading take scheduled encrypted USB snapshots and take another nightly. Keep a rotated copy off site. If overdue, show the last success, reconnect or replace media and retry. At close reconcile cash, terminal totals, vouchers, invoices and payouts.
4. Never copy only the live database because [committed changes can remain in WAL](https://www.sqlite.org/wal.html#the_wal_file). Pause writes for a consistent [SQLCipher export](https://www.zetetic.net/sqlcipher/sqlcipher-api/#sqlcipher_export) to a fresh keyed destination. Explicitly copy user_version. Reopen and verify integrity, foreign keys, schema, last checkout and totals before rotating. Before every release restore to an isolated second machine with the recovery copy, repeat checks, test a simulated sale and reseal for the replacement if needed.
5. Update outside trading. Resolve pending tenders, block new sales, retain the old package and verify a pre-update snapshot. Install, migrate, reopen and compare schema and totals before unlocking. On failure keep the failed state separately, reinstall the old package and restore the matched snapshot into a clean directory, then verify again. If trading resumed, stop and preserve later records for reconciliation before any rollback.
