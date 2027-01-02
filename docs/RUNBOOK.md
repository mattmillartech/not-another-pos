# Not Another POS runbook

How the till is built, installed and run, following [the design](design.md). The screens are in [UI.md](UI.md). Commands and checks below are targets for the build, not all of which exist yet. Ubuntu 24.04 LTS, Arch Linux, Fedora, Windows 10 and Windows 11 are all targets. The tests run on the three Linux systems and on Windows Server 2025, so Windows 10 and 11 still need a check on a real machine. CI builds a self-contained .deb, an Arch package from the PKGBUILD, an .rpm and a Windows installer; none is released yet (see [packaging](../packaging/README.md)). The first Linux trial on the till will use Ubuntu.

## Ground rules

Use invented fixtures only. Keep shop data, photographs, exports, credentials, device addresses and raw logs out of public history; use `napos --support-bundle DIR --output support.zip` when sharing diagnostics with support (see [Diagnostics and support bundles](#diagnostics-and-support-bundles)). Get the owner's approval at the time of each install, update, restore or wipe. The till must sell without a network, scanner, printer or scale. Card processing stays on a standalone terminal.

## Build and test

Under src/napos/ put pure integer pricing, tender, refunds and reporting in domain/. Put use cases and storage and device interfaces in services/. Implement them in data/ (SQLCipher, keys and migrations) and devices/ (scale, keyboard scanner, ESC/POS printer and drawer, each with a simulator). Wire them in __main__.py. Python controllers and list models in ui/ call services. QML in ui/qml/ renders state. Use the till's SQLCipher connection only on the Qt UI thread, so queries, saves and the working out of a report happen there. Run printer, drawer and scale work, passcode hashing and checking, the reading and writing of CSV and report files, the search for pictures and automatic backups, which copy over a connection of their own, off that thread. Route scanner input only to the active lookup field, or to the barcode field in Admin while that is open. A scan is told from typing by its speed: at least three characters, none more than 50 ms after the one before, then Enter or Tab. Anything else typed is ignored. A drawer is given one second to answer and a printer five, away from the sale that is already saved, and a call that hangs is never queued up behind.

Start with Python 3.15, one exact PySide6 release, sqlcipher3 and argon2-cffi. Commit uv.lock. From the repo root run:

    uv sync --locked --extra agent
    uv run --locked ruff check .
    uv run --locked ruff format --check .
    uv run --locked python scripts/lint_qml.py
    uv run --locked --extra agent mypy src/napos scripts packaging/ci/check_installed.py packaging/windows/napos-kiosk-watch.pyw
    QT_QPA_PLATFORM=offscreen uv run --locked --extra agent pytest -n auto
    uv run --locked napos --demo

In Windows PowerShell, run the tests with `$env:QT_QPA_PLATFORM="offscreen"; uv run --locked --extra agent pytest -n 4 --dist loadscope`.

For packaging checks, follow [CI](../.github/workflows/ci.yml). On Linux run `sh -n` on each packaging shell script and check them together with ShellCheck. On Windows install PSScriptAnalyzer and run `Invoke-ScriptAnalyzer -Path packaging -Recurse -Severity Error, Warning`. Resolve warnings as well as errors.

Command-line flags for `napos` (either `--demo` or `--trial DIR` is required):

- `--demo`: made-up products, nothing saved.
- `--trial DIR`: save sales in an encrypted database in `DIR`.
- `--fullscreen`: open the till window fullscreen for kiosk displays; valid with `--demo` or `--trial DIR`.
- `--agent-dir DIR`: set the exchange folder for agent access; requires `--trial DIR`.
- `--restore BACKUP`: put `BACKUP` into `--trial DIR` and stop; requires `--trial DIR` and accepts no other flags.
- `--sample-payouts`: add invented payees and payouts to a `--trial DIR` folder that has none, then stop; requires `--trial DIR` and accepts no other flags.
- `--web-admin CONFIG`: enable the local client-certificate portal; requires a running `--trial DIR` (cannot be combined with `--demo`, `--restore` or `--sample-payouts`).

After a change to a screen, run `uv run --locked python scripts/screenshots.py`, look at what changed in docs/screens and commit it with the change. It works the real screens with the made-up products, offscreen, and the recovery key it shows opens nothing. A test checks that every picture there is still made.

Optionally install the external `pre-commit` tool separately and run `pre-commit install` (or run `uvx pre-commit run --all-files` without installing it globally) to check formatting and basic file hygiene locally before committing; `pre-commit` is not declared in `pyproject.toml`, and the required Python, QML, workflow and test checks run through `uv run --locked` alongside the native packaging script checks (`sh -n` and ShellCheck on Linux, PowerShell parser and PSScriptAnalyzer on Windows). The demo keeps everything in memory. `napos --trial DIR` creates both `till.db` and `till.key` in `DIR` and saves sales, products and tax in that encrypted database, with made-up products. Only one till can have `DIR` open: a second one says so and stops. The system holds that lock on `till.lock` and lets go of it however the till ends, so the file never needs deleting. Neither do `till.open`, `till.checking` and their `.ask` files, which tell a backup and a starting till about each other in the same way. A folder that cannot be locked, as on some network drives, is refused. The demo has a simulated receipt printer and cash drawer and says so on screen. A trial uses the real printer, drawer and scale chosen under Admin, Settings, Printer, drawer and scale, and has none until then; its receipts are headed as a trial. Printer and serial port lists refresh only when entering the Printer, drawer and scale (`Devices`) screen, so after hot-plugging a USB printer or serial adapter, leave and reopen `Devices` to see it. The printer is any ESC/POS printer, 80 or 58 mm: on Windows, an installed spooler queue that accepts `RAW` print jobs sent past its driver; on Linux, a direct USB device file `/dev/usb/lp*` (or a udev symlink in `/dev` or `/dev/usb` pointing to it) via `usblp` rather than CUPS, which needs the user in the `lp` group (and CUPS not holding the USB device). Receipts use ESC/POS code table `0` (`PC437`); characters outside `PC437` that cannot be folded to ASCII, such as `€`, are replaced with `?`. An expired job that is still waiting for the shared printer is discarded. The till closes a Linux device to cancel a pending USB transfer and asks the Windows spooler to delete a failed or timed-out job. If the till says a job or drawer pulse is unconfirmed, check the printer and clear any pending job before retrying or using the drawer key. The drawer plugs into the printer and is pulsed on pin 2. The scale is one that sends its weight over and over on a serial port (often called the CAS PD-II or AP format, 8 data bits, no parity, 1 stop bit) at one of the four supported baud rates (`9600`, `2400`, `4800`, or `19200`), and the till only listens, so it never zeroes or tares it. Readings older than `5.0` seconds are treated as stale and refused, and the scale's unit (`kg`, `lb`, `g`, or `oz`) is automatically converted to the product's pricing unit. Gross readings and captured tare are converted exactly once to integer thousandths of that unit, rounding halves up; preset and typed tare are already in the pricing unit. Net is their difference and is the quantity saved for receipts, refunds and reports. On Linux the serial port needs the `dialout` group, or `uucp` on Arch, and udev symlinks (such as `/dev/scale`) are discovered alongside raw device paths. A USB barcode scanner that types like a keyboard works in both; set it to send Enter or Tab after each code. The made-up products have barcodes from 0001001 (bread) to 0001016 (cloth bag). An optional customer-facing second display also works in both when connected before startup as an extended, non-overlapping desktop: it opens full-screen, accepts no taps or typing, never takes focus from the clerk screen, closes automatically with the main till, and never blocks selling if absent or unable to open (see [Customer display](#customer-display)). Never copy `till.key` into database backups. The till limits both files to its own account, and `DIR` too when it was new or empty; a folder already in use keeps its permissions. On Windows 10 and Windows 11 the system and administrators keep access, and `DIR` still belongs inside the user's private profile folder. A disk that cannot hold permissions, such as a FAT USB stick, is refused for a new `till.key` but works for backups, which are encrypted. The first start of a trial shows a 64-digit recovery key on its setup screen: write it down, store it away from the till, set the shop's name and cash rounding if you wish, and choose the admin passcode. A till closed before that shows the same key at the next start, and so does one set up by an earlier version whose admin has no passcode yet. One whose admin has a passcode does not show it again. The demo's admin passcode is 1234 and its discount code is 555 (10% off). A trial uses the admin passcode chosen at setup and starts with no discount codes. Passcodes use 4 to 8 digits and discount codes use 3 to 8 digits (up to 4 codes). Admin → Settings manages the admin passcode and the discount codes, and Admin → Settings → Staff the cashiers and their passcodes. Admin screens lock after two minutes without a touch. Five wrong passcodes or discount codes trigger a 30-second wait that doubles with each further wrong try up to 15 minutes and persists across restarts. Wrong discount code counts reset only after 8 quiet hours without a wrong entry (measured from the end of the last wait); a valid code does not reset the count. On every PR, GitHub Actions runs the first six steps (excluding `uv run --locked napos --demo`) plus packaging script linting (`sh -n` and `shellcheck` on Linux, PowerShell parser and `PSScriptAnalyzer` on Windows) and workflow linting (`uv run --locked actionlint` on Linux) on Ubuntu 24.04 and Windows Server 2025, and runs `uv sync --locked --extra agent` and `uv run --locked --extra agent pytest -n auto` on Arch Linux and Fedora. It also builds each package from `packaging/`, installs it in a clean container or runner and runs the installed till; [packaging](../packaging/README.md#what-ci-verifies) lists what that checks and what still needs a real machine. Test pure rules with pytest, services with fakes, migrations and recovery with real temporary encrypted files, and controllers and loaded QML with pytest. Verify the packaged driver reports a cipher version, opens the fixture with the right key and rejects schema reads with a wrong key or plain SQLite. CI runs that check against each installed package. Test the packaged text keyboard and real touch separately.

## Ledger and recovery

- Use one SQLCipher database in WAL mode. Set synchronous=FULL and foreign_keys=ON on each connection. Number migrations with user_version. Verify a backup before migrating. A copy being made is readable by the till's account alone from its first byte, and one that a power cut left half made is removed before the next.
- Stock counting is optional per product and size. It is a ledger of movements (received, sold, returned, corrected, thrown out) and the count is their sum. Sale movements commit with the sale; cancelled or unfinished checkouts move nothing. Record an opening count when enabling or resuming tracking. Preserve history. Post a return only for the quantity explicitly restocked. Goods sold by weight do not move a count of pieces, or the reverse, when a product changed while they were held or before they came back. Link supplier payouts to an existing receipt or create one once with the payout. Reversing payment alone leaves stock unchanged, and its receipts can be paid for again. payout_receipt holds these links, and a trigger refuses a receipt that another standing payout has. The count may go below zero and admin shows it.
- Unit cost is optional, in whole cents on product. sale_line, parked_line and pending_line keep it as it was when sold; NULL means unknown, which is not zero. Reports never read the catalogue's cost.
- A refund takes cost back only for goods that went back into stock. refund_line keeps restocked and cost_back as they were at the time, so later changes to a product change no report. Goods not put back, and goods whose stock is not counted, keep their cost with the sale. cost_back is the cost of all of the line put back so far less what came back before, so part returns leave no cent behind. Refunds saved before this have NULL in both; their sale lines have no cost either, so they report as unknown, and nothing is ever reversed for a NULL.
- catalog_audit records a manual price or cost save only when something it records changed. A decided agent proposal always has its row.
- Cash rounding is a setting (none, or a step such as 5 cents, for places that no longer use the smallest coins). Only the cash part of a payment, cash refund or cash payout is rounded, after everything else; the difference is recorded so reports balance. Apply noncash tenders first and round the final cash balance once, after discounts and tax. Keep the original tax unchanged.
- Sales tax is set for the whole till and per item. For the till: on or off (off by default), the rates, the default rate and whether shelf prices include tax. For an item: the default, no tax, or one rate. Each sale line keeps its rate and tax amount. Prices are entered either tax-included or tax-added, a setting. Save that mode too. Custom amounts default to the till tax default and save their chosen tax rate and tax mode on the line. Test both modes with discounts and partial returns. Reverse saved tax cumulatively so a full return reverses every tax cent.
- A clerk can exempt a whole sale or one line from tax only with the admin passcode. The reason, any certificate or ID and who allowed it are saved with the sale or line. Restoring tax is never undone by Undo, and another clerk needs the passcode to sell a held exempt basket.
- Sale and line notes are saved with the basket and the sale. The customer directory holds names, phone, email and a note; only names show on the selling screen, and none of it goes to logs.
- A day has an opening float. Expected drawer cash is opening float plus cash sales, less change given for other methods, plus invoices paid in cash plus float top-ups, plus or less cash corrections of the day's own sales, less cash refunds, cash payouts and cash drops. Record no-sale opens, cash drops and float top-ups in an append-only ledger with clerk, timestamp, signed amount, non-empty reason and the admin who allowed it, committing the event before sending one ESC/POS drawer pulse. The till service checks the passcode for each event, so one approval never covers another, and triggers refuse to change, delete or replace a row. Count each day's cash from the last close. A day has no midnight: it runs from one close to the next, however long that is. day_close keeps the last sale, refund, drawer event, payout and payment of an invoice it took in, so no clock can put one in two days or in none. It is append-only, and records the admin, the expected and the counted amount. What was counted is the next day's opening float: take the takings out with a cash drop, before or after the close, and put the very first float in as a float top-up. Refuse a close while any checkout holds money, or when anything was saved after the totals on screen. A till that has never been closed counts from its first sale. Use actual rounded drawer movements net of change, including linked refunds and reversals. Save the ledger position with each count. A count of bills and coins is saved with it and with the close (day_close.denominations, JSON of cents to number, empty for a lump sum), and must add up to the counted amount. Later activity (including any drawer event) requires a fresh count before final close.
- Keep payouts in payout, which is append-only, with the payee, kind, rate, unit and quantity copied in, the amount before and after cash rounding, the clerk and the approver (`authorised_by` records the approving admin or self-approving clerk). Payouts require an admin passcode by default (`0`). Under **Admin → Settings → Staff → Clerk payouts**, the owner can set optional global or per-clerk per-payout and calendar-day limits. A clerk with a passcode can self-approve their own payouts to existing payees within both limits; limits apply to the rounded cash amount. A zero per-payout limit disables self-approval. A zero daily limit removes the daily cap. Reversals do not count toward the cap. Above-limit payouts, payouts for clerks without passcodes and all reversals require an admin passcode. A reversal is a row with the opposite amounts that names the payout; triggers and a unique column allow one, of a whole payout. The payout service checks the passcode for each row, and a request number makes a retry harmless. payee_kind, payee and payout_rate are the owner's to change, and are switched off rather than deleted.
- Keep the owner's ways of paying in payment_method. domain/methods.py says which rules can go together, and CHECKs repeat it. A key never changes or goes away, so a rename or a switch-off leaves every record readable. payment and pending_payment copy the rules, and one sale has one set for each method. eligible on product, sale_line, parked_line and pending_line lists the keys of the methods for marked products that may pay for the goods. Refuse a payment that no refund could follow (`clash`). A till from before methods could be set up keeps the voucher it had if it ever took one; if it took none but its owner had marked products for it, the voucher and the marks are kept and it is switched off.
- Where a method gives change, payment keeps what was handed over and what of it paid for the sale. The rest left the drawer as cash: reports and the close add it to that method and take it off cash. Round the change, and record the difference as cash rounding. `Sale.pay_other` refuses change above FREE_CHANGE unless an admin allowed it, any above MAX_CHANGE, and more vouchers than it takes.
- Keep what an invoice is for in invoice, saved with its sale under the same number, and its payments in invoice_payment. Both are append-only. Triggers allow one exact undoing of a payment and refuse standing payments that come to more than what is owed. The invoice service checks the passcode for each. An invoice is paid in full or in parts, each rounded on its own when in cash: the amount owed is checked again inside the write, less what refunds took off and what is paid. A payment is not a sale: reports and day_close show it apart by its own ledger position. Refund what was paid on an invoice the way each part was paid, no more that way than it paid, and do not undo a payment after. A full return gives back exactly what was taken, cash rounding of the parts included.
- Store cents and thousandths of the named unit. Parse typed decimals exactly. Reject excess precision. Default: round the extended line price to cents, halves up. Apply per-line discounts (fixed amount off clamped at the extended line price, percentage off rounded halves up for admin and code discounts, or one-off unit price override) before whole-sale discounts and tax, without changing catalogue prices, and snapshot the line adjustment, with its discount label, on each saved sale line. Accept a fixed-amount code once per sale, on one line or on the whole sale. Goods sold by the piece are sold and returned in whole numbers. More of a line with a price or discount that an admin allowed needs the admin again, and Undo never brings back one that was taken off. Store each custom amount as a sale line with an empty `product_key`, unit `each`, quantity `1`, and whole cents, with no stock tracking so refunds never prompt `Put back in stock?`. Allocate admin and code whole-sale discounts proportionally across line subtotals after per-line adjustments, assigning spare cents by largest remainder then original line order. Base partial refunds on cumulative returned quantity against the saved net line amount, subtracting prior credits. A full return must reverse the exact cents.
- Store the staff discount limit on the till in hundredths of a percent. Staff percentages round down on each line, and the combined staff line discount and staff sale discount share must fit that line's extended shelf price at the configured rate. Discount labels record the staff member, approving admin or code. Recheck unpaid baskets after edits and when resuming a held basket. The setting cannot change while a checkout has funds taken or a payment pending. This preserves the exact charges on a checkout recovered after restart.
- Catalogue pictures are re-encoded as JPEGs with a longest side of 320 pixels and a limit of 64 KiB. The encrypted database stores the bytes and includes them in backups. The original file path is never stored. The picker searches at most eight locations and visits up to 512 entries per location, three levels down. It tries up to 48 of the newest JPEG, PNG or WebP candidates, each up to 12 MiB and 16 megapixels. Scanning and decoding run off the UI thread. Catalogue CSV exports and their picture folders are unencrypted.
- Save typed versus scale weight on each weighed line and expose it in reports. Save its gross weight, tare weight and tare source too, bill the net weight, and show them on receipts and refunds. Label custom amount lines on receipts and reports. Freeze name, variant, price, unit, quantity, discounts and eligible methods per line and rules per payment. Reserve a unique checkout number before taking funds. Save pending tender attempts durably before external action. Commit the completed sale, lines, payments and receipt number atomically under that number. Enforce uniqueness. On retry look up the result first. After interruption reconcile pending attempts against terminal records or physical funds before resuming. Never automatically repeat a charge or drawer pulse.
- Make reports from the saved lines, payments, refunds and payouts, never from the catalogue: sale_line keeps the category too. domain/reports.py has the money rules, and shares nothing out. Gross less discounts is what the line charged before tax, to the cent, so the discount is found by subtraction and tax inside a price is taken out of both. A report since the last close goes by the ledger positions in day_close, and one for dates by this computer's clock. Work out the goods and the money apart and compare them: goods plus cash rounding plus voucher value given up must be what was taken less given back. Tests do so against day_close with random sales. report_layout holds the saved layouts.
- Print and request the configured drawer action only after commit. On printer failure show Saved and offer a marked reprint without a drawer pulse. Record refunds immediately on confirmation as linked immutable entries, with no pending terminal approval state; keep the original sale immutable. Keep post-sale payment corrections in payment_correction, which is append-only, one row beside the payment it corrects and each naming the correction before it; triggers refuse to change, delete or replace a payment or a correction. standing_payment reads each payment as it stands now, for the sale itself: receipts, search, refunds. Periods (day close, reports) count payments as rung up in their own period and each correction, as an amount off one method and onto another, in the period it was made, so a closed day never changes. A correction moves expected drawer cash only when its sale is in the same day, since a closed day's count already holds whatever was in the drawer. --restore prints tenders with corrections applied. The service checks the admin passcode for each correction and a request number makes a retry harmless. Vouchers and methods with rules of their own are refused until a rule is decided. Record payments reversed on an unfinished sale in payment_reversal, which is append-only, before taking them off the basket. Recheck remaining quantities and tender balances inside the write transaction.
- Apply restricted methods only to eligible net value, excluding custom amount lines. Count each cent once across overlapping methods. Track face value, applied value and forfeited excess separately. On return, find feasible whole-bill returns that leave retained restricted credit covered by eligible kept goods and the kept balance fully paid. Respect original tender limits and same-form rules. Return money first within those constraints. Offer one fewer bill only if valid and it increases money returned. Block impossible combinations for review. Test mixed tenders, overlapping eligibility, no change, repeated partial returns, changed catalogue rules, and double submission.
- Keep held baskets in parked_cart and parked_line, apart from sales, payments and stock. Mark a resumed one and delete it in the transaction that saves its sale. Park the basket on screen and resume another in one transaction. Keep its checkout number, so payments reversed before it was held stay with its sale. Never hold a part-paid sale.
- Keep a checkout with taken or pending payments in pending_checkout, pending_line and pending_payment, with its total. Its lines use the columns of parked_line. Write it with each payment, and before a card amount is shown to be keyed in; if that write fails, take the payment back off. Write a sale paid in full there only when saving the sale fails. Delete it in the transaction that saves the sale or records the reversal. Link it to the parked cart it was resumed from, and leave that cart out of the parked list meanwhile. On restart compare the total worked out again with the saved one, and if they differ allow only a reversal.
- Money goes back by the payment it came from: an invoice is reduced first, then each card, then cash. The clerk may give a card amount as cash. Cash is rounded on the running total for the sale, so returns made one at a time never pay out more than one return would. Cash given back is never more than the money taken for the sale and not yet returned to a card, rounded down to a coin. A card gets no more than is left of that money either, so card money given as cash and rounded up leaves a cent or two less for the card. The refund commits immediately on confirmation as a linked immutable entry with no pending terminal approval state, and the saved handover screen shows any card refund amount for the operator to enter on the standalone terminal. A refund is saved only if it still matches what the clerk confirmed. A held method that gave change, such as a gift certificate, gets back what it really paid, cash rounding included: never more than that, and all of it once everything is back.
- Gift cards and store credit are an append-only ledger (stored_value_entry). A checkout holds what it redeems from the moment it is saved; reversing gives back what it holds. Money for a card is a liability until spent: total sales count it when it is spent, and reports show cards sold less cards refunded apart from goods. Reports and reprints show liability and balances as of their own time. A code typed wrongly five times is only slowed, and the count does not survive a restart.
- A backup is exported on its own connection, checked, then renamed into place. The export is one moment of the database, so the till goes on selling while it is made.
- Store only salted Argon2id passcode hashes and limit retries. Currently, every till stores the random database key in an account-only `till.key` file, and operators must understand that a stolen whole till can open the database. Sealing the key to a working TPM 2.0 is planned and not yet built (once built, never leave a spare plaintext key beside a sealed key). Show the recovery key on the setup screen, at each start until the owner confirms it and chooses the admin passcode, then never again. Never log it, print it to a terminal or save it as text. Log error codes without raw device input, secrets or sale contents.

### Diagnostics and support bundles

To inspect a till folder without modifying it — including while a till is running, over SSH, or on a read-only volume — run `--doctor`. It reports Python, PySide6/Qt, and SQLCipher versions, OS platform, folder permissions and ownership, free disk space, read-only `till.lock` status, `till.db` 16-byte header inspection (flagging plain SQLite or clearly invalid headers without reading `till.key` or opening the database; run `napos --health DIR` on a closed till for full decryption and integrity verification), startup DB/key/WAL consistency checks, and the presence and sizes of `till.db`, `till.db-wal`, `till.db-shm`, `till.key`, `till.restoring`, and `logs/` files. It never creates `logs/` or lock files and exits `0` when healthy or `1` when checks fail.

To share troubleshooting logs without risking leaking `till.key`, `till.db*`, or unredacted crash/supervisor traces, run `--support-bundle DIR --output ZIP` instead of collecting raw log files or archiving `DIR` by hand. It writes a restricted ZIP archive (via atomic staged publication) containing only `doctor.txt` (with `logs/` inventory restricted to allowlisted filenames) and allowlisted regular files from `DIR/logs` (`napos.log`, `napos.log.<N>`, `crash.log`, `supervisor.log`, `supervisor.log.<N>`), streamed and re-redacted through `sanitize_text` within bounded per-file and aggregate size limits. It skips symlinks, junctions, and hard-linked files, excludes `till.key`, `till.db*`, backups, `replaced-*`, and unknown files, and refuses to write `--output` inside `DIR` (the packaged kiosk keeps `DIR` in `~/.local/share/napos/till` on Linux, and the Windows shortcuts use `%LOCALAPPDATA%\napos\till`):

- Source checkout (from the repository root):

  ```
  uv run --locked napos --doctor DIR
  uv run --locked napos --support-bundle DIR --output support.zip
  ```

- Packaged Ubuntu 24.04 LTS, Arch Linux and Fedora:

  ```
  napos --doctor DIR
  napos --support-bundle DIR --output support.zip
  ```

- Packaged Windows 10 and Windows 11 (Command Prompt):

  ```
  napos --doctor DIR
  napos --support-bundle DIR --output support.zip
  ```

### Recovering a missing `till.key`

If `till.key` is missing beside `till.db`, startup stops with `FileNotFoundError` (`till.db has no key file beside it. Restore till.key from the recovery key.`). To recreate `DIR/till.key` from the written 64-hex recovery key without putting the key in command arguments or shell history, pass it on standard input (the packaged kiosk keeps `DIR` in `~/.local/share/napos/till` on Linux, and the Windows shortcuts use `%LOCALAPPDATA%\napos\till`):

- Source checkout (from the repository root):

  ```
  uv run --locked python -c "import pathlib, sys; from napos.data.keys import restore_key; restore_key(pathlib.Path(sys.argv[1]) / 'till.key', input('Recovery key: '))" DIR
  ```

- Packaged Ubuntu 24.04 LTS:

  ```
  /opt/napos/python/bin/python3 -I -c "import pathlib, sys; from napos.data.keys import restore_key; restore_key(pathlib.Path(sys.argv[1]) / 'till.key', input('Recovery key: '))" DIR
  ```

- Packaged Arch Linux and Fedora:

  ```
  /usr/bin/python3 -I -c "import pathlib, sys; sys.path.insert(0, '/usr/lib/napos-runtime'); from napos.data.keys import restore_key; restore_key(pathlib.Path(sys.argv[1]) / 'till.key', input('Recovery key: '))" DIR
  ```

- Packaged Windows 10 and Windows 11 (Command Prompt):

  ```
  "%LOCALAPPDATA%\Programs\Not Another POS\napos-runtime\python.exe" -I -c "import pathlib, sys; from napos.data.keys import restore_key; restore_key(pathlib.Path(sys.argv[1]) / 'till.key', input('Recovery key: '))" DIR
  ```

Enter the spaced 64-hex recovery key at the prompt and press Enter. This calls `napos.data.keys.restore_key`, creates `DIR/till.key` in binary mode without overwriting an existing file, restricts permissions before writing the 32 raw bytes (`0o600` owner-only permissions on Linux — Ubuntu 24.04 LTS, Arch Linux and Fedora — and `icacls.exe` owner-only ACLs on Windows 10 and Windows 11, keeping SYSTEM and Administrators), and flushes it to disk. Always pass the recovery key via standard input rather than command arguments; if you ever typed it directly into a shell command, clear your shell history afterward so the secret does not stay in shell logs. Once `DIR/till.key` is restored, reopen `till.db`:

- Source checkout (from the repository root): `uv run --locked napos --trial DIR`
- Packaged Ubuntu 24.04 LTS, Arch Linux and Fedora: `napos --trial DIR`
- Packaged Windows 10 and Windows 11 (Command Prompt): `napos --trial DIR` (or the Start Menu shortcut for the default `%LOCALAPPDATA%\napos\till` folder)

### Automatic backups

A trial takes them once a folder is chosen under **Admin → Settings → Backups**, best on a USB stick. The till makes a folder of its own there, `napos-backups-` and six characters, and writes to it from a thread of its own, so a sale never waits. It takes one copy at once, then one every 30 minutes while it is on, the night included, named `napos-YYYYMMDD-HHMMSSZ.db` by the time in UTC. Each is the encrypted database, read back before it takes its name. The newest 48 are kept, and the last of each of 30 days. Copies dated later than the one just made, from a clock that was or is wrong, are kept by the same rule among themselves. When the drive is full, the till removes its own oldest copies one at a time and tries again, but never the newest, nor the newest not dated ahead. Before each removal it checks that the free space and the copies it may still remove would make room; where they would not, as when other files fill the drive, it removes no more and says the drive is full. A copy that will not be removed is not counted, so others may already have gone by then. It removes no file it did not name. Closing the till takes one more copy and waits up to 15 seconds for it, so the screen may stay for a moment; a drive that does not answer is given up on, and the last good copy is then the one Admin showed. `till.key` is never copied. Admin shows the last good backup and the last error, and a failed one is tried again every minute. The header says **NO BACKUP SET UP** until a folder is chosen, and **BACKUP OVERDUE** once there has been no good copy for two hours; a folder with no copy yet counts from when it was chosen. Tapping the warning opens **Backups**. The demo saves nothing and takes none.

A drive that stops answering holds up only the copies to that folder: choose another folder, or restart the till to use the same path again. If **Use this folder** itself does not return, copies carry on to the folder chosen before; tap **Cancel** (or leave the Backups screen) to give up that choice. A stick plugged in while the chooser is open shows after tapping **Look again**. Leaving the screen, or letting it lock, gives up a choice that has not finished, so check the folder shown when you return. Each copy is first written beside `till.db` and then copied to the drive, so the till's own disk needs room for one more of the database, and a drive that stops answering never holds up the database or its log. A folder that is missing counts as not connected and is not made again, so an unplugged stick cannot leave copies piling up on the till's own disk. Putting the stick back is enough, if it appears under the same path. A different stick, or one that now appears under another path or drive letter, has to be chosen again. To keep a copy away from the shop, choose each of two sticks once; after that they can be swapped without choosing again, as long as both appear under the same path (on Linux that usually means the same volume label). The till does not mount drives: the desktop it runs on must do that for its account.

### Putting a backup back

Close the till, then run the restore command for your install (the packaged kiosk keeps `DIR` in `~/.local/share/napos/till` on Linux, and the Windows shortcuts use `%LOCALAPPDATA%\napos\till`):

- Source checkout (from the repository root):

  ```
  uv run --locked napos --restore BACKUP.db --trial DIR
  ```

- Packaged Ubuntu 24.04 LTS, Arch Linux and Fedora:

  ```
  napos --restore BACKUP.db --trial DIR
  ```

- Packaged Windows 10 and Windows 11 (Command Prompt):

  ```
  napos --restore BACKUP.db --trial DIR
  ```

It refuses while a till has `DIR` open. It first makes everything it will put in place in `DIR/till.restoring.part` and checks the database there: it opens with the key, SQLCipher's page check and SQLite's integrity and foreign key checks pass, and this version of the till knows its schema. A backup that fails a check, or a restore stopped up to this point, changes none of the till's files. A check that the disk stops is reported as not made, not as a bad backup. A backup opens only with the key of the till that made it. That key is `DIR/till.key`. Where there is none, or it does not open the backup, as on a new computer whose till was already started once, the command asks for the recovery key of the till that made the backup, without showing it.

Then it renames that folder to `DIR/till.restoring`, and from there it only goes forward. It moves `till.key`, if it is writing a new one, and then `till.db`, `till.db-wal` and `till.db-shm` to `DIR/replaced-DATE-TIME-xxxx`, renames the checked files into their places, the database last, and removes `till.restoring`. The till refuses to start while `till.restoring` is there. If the command says **the restore is not finished**, or was cut off, as by a power cut, run it again, and do not move or delete anything in `DIR`: it finishes the earlier restore from where it stopped, without needing the backup, and says so. Run it once more if you then want a different backup. A `replaced-` folder may hold a key beside the database it opens, so look after it as you do `DIR`.

It prints how many sales the backup holds, their total, the amount for each way of paying, the amount refunded by each way and what was paid on invoices later by each way: set them beside the close records and terminal totals. Run it as the account that runs the till: on Linux it refuses a `DIR` that belongs to another account, and `sudo` making one inside another account's folder. On Windows it cannot tell, so sign in as that account. Keep the `replaced-` folder. It may hold sales newer than the backup, which have to be reconciled by hand, and their receipt numbers will be used again. Then start the till with `--trial DIR`. **Nothing was restored** means just that. **The restore is finished, but** something after it failed means the backup is in place; check the figures on the till and the disk, and keep any `replaced-` folder.

Do not restore by copying files over. If it ever has to be done, move `till.db`, `till.db-wal` and `till.db-shm` together to a folder of their own first, and keep them: a till that stopped unexpectedly has saved sales in `till.db-wal` that are not in `till.db`.

Startup refuses a `till.db-wal` that does not belong to `till.db`, and changes neither file; move `till.db-wal` and `till.db-shm` aside and start again. It can tell only when the log was written under another salt, as when a newly made backup is put back over the till it was taken from. It cannot tell for a plain file copy of the same database, or for a backup put back again over a till already started from that same backup: it would replay the later log onto it. So always move the three together, as `--restore` does.

A log left beside `till.db` is checked on a copy made in `DIR`, so a restart needs free space of about the size of `till.db` plus twice the log. If the copy cannot be made, the till does not open and changes neither file: free some space and start again, and do not delete the log. It also refuses when `till.db` reads cleanly neither with the log nor without it. Sales in the log may still be recoverable, so before restoring anything copy `till.db`, `till.db-wal` and `till.db-shm` together to another drive and delete nothing; only then move the three out of `DIR` and put a backup back as above.

A backup of a running till does not check the log: the till did when it started. While a till is still starting, or another backup is checking, a backup is refused; try again shortly. So it is for a running till that could not mark itself open: close it first. A till started during that check says so.

### Configuration export and import (trial to production)

Use **Admin → Settings → Config export & import** to move merchant-specific configuration from an evaluation or trial till into a freshly initialized production profile without restoring the trial database or its transactions. This workflow is strictly authenticated admin-only (unauthenticated and clerk sessions are rejected at both service and UI layers) and produces a versioned, portable UTF-8 JSON bundle (`napos-config-YYYYMMDD-HHMMSSZ.napos-config.json`, `schema: "napos.profile_config"`, `schema_version: 1`, max 2 MiB).

#### When to use configuration export/import vs full encrypted backup/restore

- **Use Configuration export & import** when starting a clean production till (or provisioning a second till) and you want to reuse merchant branding, receipt text, preferences, and nonsecret settings without carrying over trial sales, stock movements, audit logs, staff passcodes, or recovery keys. Never restore a trial database onto a production till as a configuration migration.
- **Use Full encrypted backup & `--restore`** ([Automatic backups](#automatic-backups), [Putting a backup back](#putting-a-backup-back)) for disaster recovery, hardware replacement, or rollback of an existing till where you must preserve the full encrypted ledger of sales, refunds, stock movements, day closes, invoices, payouts, and audit history.

#### Supported fields included in configuration bundles

- **Shop & receipt identity (`config.shop`)**: `name` (`shop.name`), `receipt_header` (`shop.receipt_header`, up to 2 lines), `receipt_footer` (`shop.receipt_footer`), `cash_step` (`cash.step`: `1`, `5`, or `10`), and `currency_precision` (fixed at `2` minor-unit decimal places).
- **Theme & branding (`config.branding`)**: `theme` (`branding.theme`, curated preset key), `receipt_logo` (`branding.receipt_logo`), and `logo_png_base64` (`branding.logo_png`, validated PNG up to 512 KiB, mirrored on import to `<till_folder>/branding/logo.png` so it persists across restarts).
- **Business & UI preferences (`config.preferences`)**: `manual_weight_admin` (`weigh.manual_weight_admin`), `manual_tare_admin` (`weigh.manual_tare_admin`), `weigh_unit` (`weigh.unit`: `kg`, `lb`, `g`, `oz`), `custom_amount_passcode` (`custom_amount.passcode`), `drawer_passcode` (`drawer.passcode`), `staff_discount_limit` (`staff_discount.limit`, `0..10000` hundredths of a percent), `invoice_default_terms` (`invoice.default_terms`), `clerk_payout_limit` (`payouts.clerk_limit`), and `clerk_daily_limit` (`payouts.clerk_daily`).
- **Portable device preferences (`config.device_preferences`)**: `paper_columns` (`device.columns`: `48` for 80 mm or `32` for 58 mm) and `scale_baud` (`device.scale_baud`: `9600`, `2400`, `4800`, or `19200`).
- **Hardware-dependent bindings (`config.hardware_bindings`, review-only)**: `printer` (`device.printer`), `drawer` (`device.drawer`), and `scale_port` (`device.scale_port`). These are exported as reference hints only and are **never silently activated** on import; the preview surfaces them for explicit review and rebinding under **Admin → Settings → Printer, drawer and scale**, and neither export nor import ever opens hardware, prints, pulses a cash drawer, or initiates a payment.
- **Sales tax (`config.tax`, target-ownership guarded)**: `enabled`, `included`, `default`, and `rates` (`key`, `name`, `points`).
- **Custom payment methods (`config.payment_methods`, add-only guarded)**: `key`, `name`, `face`, `restricted`, `same_form`, `change`, `active`.
- **Saved report layouts (`config.report_layouts`)**: `name`, `report`, `group`, `columns`, `period`, `first_day`, `last_day`.

#### Intentional exclusions (never exported; rejected if present on import)

- **Transactions, ledgers, and operational state**: sales, receipts/receipt numbers, refunds, payments, payment corrections/reversals, stock movements, cash drawer events, parked carts, pending checkouts, day closes, live drawer counts (`day_close.count`), payouts, invoices, stored-value cards/entries, and `catalog_audit` history.
- **Migrated business directories & catalog**: products, prices, stock counts, product pictures (migrated separately via Admin → Import CSV), customers, payees, and payout rates.
- **Credentials, secrets, keys, and permissions**: staff accounts and Argon2id passcode hashes (`person`), per-clerk payout overrides (`payouts.clerk_own`), per-clerk staff discount limits (`staff_discount.own`), per-clerk refund allowances (`refunds.clerk_allow`), discount codes (`discount_code`), lockout counters (`codes.tries`), `till.key` / recovery keys, TLS/mTLS certificates, `access.json`, `administrator.txt`, host backup paths/timestamps/IDs (`backup.*`), and setup flags (`setup.done`, `setup.recovery_confirmed`).

#### Ownership, conflict, and safety policy

- **Preview & explicit confirmation**: Import validates schema version, field types/bounds, forbidden keys, portable paths, and full PNG decoding off-thread using a bounded read cap, then shows a field-level preview/diff before any write. Malformed, corrupt, oversized, secret-bearing, incompatible-version, symlink/reparse, or `.db` database files are rejected with zero changes to the target. If target configuration changes before confirmation, the preview refreshes and requires re-confirmation.
- **Database transaction & logo sidecar sync**: All accepted database updates commit in a single SQLite transaction; any database failure rolls back completely. The local `<till_folder>/branding/logo.png` sidecar is mirrored after the database commits (SQLite and filesystem updates are separate operations); if the sidecar write, replace, or removal fails, the till reports that the configuration is saved in the database with logo sync pending, and retrying the import or restarting the till reconciles the sidecar without duplicating database or audit records. Re-importing the same bundle produces zero database changes.
- **Safe export paths**: Exports stage to an exclusively created temporary file (`O_CREAT | O_EXCL`, restricted to owner-only permissions before publication—via `0o600` creation and descriptor `fchmod` on POSIX, and identity-checked ACL restriction on Windows—and `fsync`ed), record its `(st_dev, st_ino)` identity from `os.fstat(fd)`, verify that staged identity via `lstat` (no symlink/reparse follow) before publication, and publish via an atomic non-overwriting OS operation (`renameat2(..., RENAME_NOREPLACE)` / hard-link on Linux, no-replace rename on Windows). Post-publication code never mutates permissions on the target pathname and verifies via `lstat` that the published target still refers to the exact owned `(st_dev, st_ino)`, failing closed with a sanitized error on unexpected path changes; error cleanup unlinks the temporary path only when `lstat` confirms it is a regular non-symlink file matching the owned `(st_dev, st_ino)`, never deleting a substituted temp file, an unverifiable path, or another writer's target. Exporting to a folder automatically disambiguates same-second filename collisions rather than overwriting an earlier export, and exporting to an explicit file path refuses existing files and non-`.json` / database paths. Filesystems that do not support atomic non-overwriting publication or verifiable file identity (`st_ino == 0`) fail closed without overwriting or deleting existing files. Note: because standard unprivileged OS APIs do not provide atomic "publish-by-fd" or "unlink-if-inode-matches" syscalls across all supported filesystems, POSIX and Windows pathname operations rely on bounded pre/post-operation `(st_dev, st_ino)` identity verification rather than kernel atomic fd-unlink/publish, so a minimal kernel-scheduling window remains if another privileged/same-user process concurrently swaps paths inside the export directory.
- **Catalog, products, prices, and tax ownership**: Config import never touches `product`, prices, or stock. If the target till already has products, sales, or configured tax rates (for example, after CSV catalog migration), `config.tax` is **preserved** on the target and flagged in the preview rather than overwritten.
- **Currency precision lock**: `currency_precision` is validated as `2` (integer minor units) and cannot be altered by config import when products or sales exist.
- **Pending checkout guard**: Changing `staff_discount_limit` is blocked while an unfinished checkout exists.
- **Payment methods & report layouts**: Existing target payment methods are preserved (add-only for non-colliding methods, respecting the 8-active-method cap). Report layouts merge by case-insensitive name without deleting target-only layouts.

## Delivery gates

1. **Sell in demo.** All money rules and tests including vouchers, invoices, discounts, custom amounts, payment reversals on unfinished checkouts, refunds and post-sale payment corrections. Encrypted storage, product sizes, manual weights, stock counts, cash rounding and tax, split checkout and crash recovery. Try the packaged app early on low-end hardware with rapid scans, scrolling photos and an unplugged printer. Check each scan appears exactly once and touch remains responsive.
2. **Operate.** Admin and discount authorization, catalogue import from outside the repo, catalogue-only export, stock receiving and correction, settings, refunds, payouts, configurable reports, exports and claim sheets.
3. **Install.** Real peripherals, kiosk startup, backup warning, update and rollback drills. Test unplugging each device during a sale.
4. **Trial.** Shadow the incumbent with isolated records and no duplicate charges or drawer actions. Compare sales, discounts, returns, payouts and totals per tender at close. Resolve every difference and prove restore before switching.

Each gate requires passing CI, hands-on checks of its screens at 1024×768 and updated instructions. Accounting integration is out of scope. For trial tills, see [local web administration](web-admin.md) for experimental browser edits and the [agent connector](agent-connector.md) for catalogue proposals.

## Install and operate

1. Image the existing disk and prove restoration on separate media. Install the trial OS with a dedicated unprivileged auto-login account. Install the tagged package, which carries its locked dependencies (under /opt/napos on Ubuntu), and keep writable data separate. Use device-specific udev permissions (`lp` for USB printers, `dialout` or Arch `uucp` for serial scales) and stable udev symlinks (for serial scales and for USB printers in `/dev` or `/dev/usb` pointing to `/dev/usb/lp*`); after hot-plugging a device, leave and reopen `Devices` to refresh the choices. If using an optional customer-facing second monitor, connect it and configure **Extend** (non-overlapping) display mode before launching the till; after hot-plugging a monitor, restart the till between sales ([Customer display](#customer-display)). Launch in the graphical session with supervised restart. Disable suspend during trading.
2. Set the admin passcode and test recovery on another machine. In training mode check scale units and unstable readings, scanner suffix, print, drawer, sale, refund, payout and report. Verify a restart with an unresolved checkout.
3. At opening settle any **Unfinished checkout** on the Start screen against the terminal record and the drawer. Plug in the backup stick. The first time, choose its folder under **Admin → Settings → Backups** ([Automatic backups](#automatic-backups)). Look for a backup warning in the header now and at close. Swap in the off-site stick on a regular day. A verified encrypted copy can also be taken by hand while the till is closed (the packaged kiosk keeps `DIR` in `~/.local/share/napos/till` on Linux, and the Windows shortcuts use `%LOCALAPPDATA%\napos\till`):

   - Source checkout (from the repository root):

     ```
     uv run --locked python -c "import pathlib, sys; from napos.data.database import backup; from napos.data.keys import read_key; d = pathlib.Path(sys.argv[1]); backup(d / 'till.db', pathlib.Path(sys.argv[2]), read_key(d / 'till.key'))" DIR BACKUP.db
     ```

   - Packaged Ubuntu 24.04 LTS:

     ```
     /opt/napos/python/bin/python3 -I -c "import pathlib, sys; from napos.data.database import backup; from napos.data.keys import read_key; d = pathlib.Path(sys.argv[1]); backup(d / 'till.db', pathlib.Path(sys.argv[2]), read_key(d / 'till.key'))" DIR BACKUP.db
     ```

   - Packaged Arch Linux and Fedora:

     ```
     /usr/bin/python3 -I -c "import pathlib, sys; sys.path.insert(0, '/usr/lib/napos-runtime'); from napos.data.database import backup; from napos.data.keys import read_key; d = pathlib.Path(sys.argv[1]); backup(d / 'till.db', pathlib.Path(sys.argv[2]), read_key(d / 'till.key'))" DIR BACKUP.db
     ```

   - Packaged Windows 10 and Windows 11 (Command Prompt):

     ```
     "%LOCALAPPDATA%\Programs\Not Another POS\napos-runtime\python.exe" -I -c "import pathlib, sys; from napos.data.database import backup; from napos.data.keys import read_key; d = pathlib.Path(sys.argv[1]); backup(d / 'till.db', pathlib.Path(sys.argv[2]), read_key(d / 'till.key'))" DIR BACKUP.db
     ```

   Never copy `till.key` into database backups. At close reconcile cash, terminal totals, vouchers, invoices and payouts.
4. Never copy only the live database because [committed changes can remain in WAL](https://www.sqlite.org/wal.html#the_wal_file). A consistent [SQLCipher export](https://www.zetetic.net/sqlcipher/sqlcipher-api/#sqlcipher_export) to a fresh keyed destination, as the till's backups are, needs no pause in selling. It copies `user_version`, and is reopened and checked (pages, integrity, foreign keys, schema version, no sales missing) before it takes its name and before any older copy is removed. Before every release, and before switching from the incumbent, prove a restore on an isolated second machine with `--restore` and the written recovery key (the command for each install is under [Putting a backup back](#putting-a-backup-back)), compare the printed count and totals with the till's own report, start it and test a simulated sale (resealing for replacement hardware is planned future behavior once TPM 2.0 sealing is built). Keep the shop's backup sticks out of that machine: the restored till still has the same folder setting, and would write its copies there and rotate the till's own.
5. Update outside trading. Resolve pending tenders, block new sales, retain the old package and verify a pre-update snapshot. Install, migrate, reopen and compare schema and totals before unlocking. On failure keep the failed state separately, reinstall the old package and restore the matched snapshot into a clean directory, then verify again. A package from before `--restore` needs the files copied by hand, as under [Putting a backup back](#putting-a-backup-back). If trading resumed, stop and preserve later records for reconciliation before any rollback.

## Customer display

- **Extended desktop required**: set the operating system display mode to **Extend** and make sure the two desktop areas do not overlap. The till ignores duplicated/mirrored or overlapping displays (and mirroring can expose clerk controls to customers).
- **Startup-only detection**: the till checks for a second screen once at startup. Connect the monitor and configure **Extend** before opening the till; if you plug in a monitor or switch from mirroring to **Extend** while the till is running, restart the till between sales.
- **Non-interactive full-screen window**: the customer window opens full-screen on the second display, accepts no taps or typing, and never takes focus from the clerk screen.
- **Automatic close**: the customer window closes automatically when the main till closes (and dismisses itself if its screen disconnects or starts overlapping the clerk screen).
- **Non-blocking fallback**: with no second display the till quietly continues selling. If opening the customer window fails, the till logs the failure and continues selling.

If the customer screen is blank or missing, check its cable and input, confirm the operating system shows two separate non-overlapping desktops in **Extend** mode, and restart the till between sales.

## Logs and kiosk restarts

Runtime logs are written under `DIR/logs` for a `--trial DIR` till. When no `--trial`
folder is active (such as `--demo`) or the log directory cannot be prepared, `napos` falls back to
`$XDG_STATE_HOME/napos/logs` (default `~/.local/state/napos/logs`) on Linux and
`%LOCALAPPDATA%\napos\logs` on Windows. If a file cannot be opened in a prepared directory, logs may be missing. Keep these files private and out of public history.

- `DIR/logs/napos.log` records `INFO` and higher messages (including unhandled Python and
  thread exceptions under `napos.crash`), rotates at 1 MiB per file and keeps 5 backups.
- `DIR/logs/crash.log` receives native `faulthandler` trace dumps for all threads and is
  truncated on startup if it has reached 1 MiB.
- `DIR/logs/supervisor.log` (or the fallback log folder when no `--trial` folder is
  passed) is written by the Windows kiosk watcher with bounded crash-exit records,
  rotating at 256 KiB per file with 2 backups.

Check access before collecting logs. Permission changes are best effort. The intended settings are (`0o700` for folders and `0o600` for
active and rotated files on Linux; private owner-only ACLs keeping `SYSTEM` and
`Administrators` on Windows). Native dumps and terminal tracebacks may contain sensitive data. In formatted log records, `napos` redacts recognized patterns including
64-hex recovery keys (spaced, hyphenated or continuous), SQLCipher `PRAGMA key` values,
Argon2 hashes, secret key-value fields (`passcode`, `password`, `recovery_key`, `secret`,
`token`, `api_key`, `authorization`) and email addresses. `WARNING` and higher messages
are also written to `stderr` when it is attached and writable (such as a terminal or
systemd journal pipe, not Windows `pythonw`), and Qt and QML messages are captured under
the `napos.qt` logger.

A busy till lock returns code `3` (`COULD_NOT_START`). Other errors opening a till,
such as a missing `till.key`, show a dialog and return code `3` when stderr is
outside a terminal. In a terminal these other errors propagate. GUI initialization
errors can also propagate and trigger restarts. Both kiosk supervisors treat exit
code `3` as final and stop automatic restarts so the error dialog does not loop:

- **Linux systemd (`napos-kiosk.service`)**: configured with `Restart=on-failure`,
  `RestartSec=3` (3-second delay between crash restarts), `RestartPreventExitStatus=3`,
  `StartLimitIntervalSec=60` and `StartLimitBurst=5` (halts after 5 starts within
  60 seconds). Check `journalctl --user -u napos-kiosk.service` alongside `DIR/logs/napos.log`
  and `DIR/logs/crash.log`. After fixing the cause on a user service that hit its start
  limit, run `systemctl --user reset-failed napos-kiosk.service` before
  `systemctl --user start napos-kiosk.service`.
- **Windows kiosk watcher (`napos-kiosk-watch.pyw`)**: stops restarting on exit codes `0`
  (normal close) and `3` (`COULD_NOT_START`), waits 3 seconds between crash restarts,
  halts after 5 consecutive runs shorter than 60 seconds, writes each crash exit to
  `supervisor.log` (256 KiB per file, 2 backups), and shows an error dialog naming the
  logs folder when it gives up. Check the displayed error, `napos.log`, `crash.log`,
  `supervisor.log` and disk space, then fix the cause before restarting.

## Offline maintenance

### Verify a finished backup

Run `napos --verify-backup FILE` and enter the recovery key at the prompt. Keep the key out of command arguments and logs. The check reads a temporary copy, verifies database integrity and references, and prints the sale count. Compare it with the count expected at backup time. Verification does not restore or upgrade the till. A failed check can also mean a wrong key, an incomplete copy, or unavailable storage.

### Rotate a closed till's key

Use a private graphical desktop with no screen sharing or recording. Close the till cleanly, keep a verified backup and its old recovery key, and run `napos --rotate-key DIR`. Store the key shown in the confirmation window securely and retype it to confirm. The operation checks a private re-encrypted copy before switching files. After an interruption, keep the till closed and check whether `DIR/till.restoring` exists. Use `napos --resume DIR` to finish a pending switch. This command rechecks the marker under lock and cannot start a new restore. If it is absent, do not run restore. A fresh restore could replace newer sales. Run the closed-till health check to confirm the installed key works. Keep both recorded recovery keys. Rotation clears the automatic backup destination and starts a separate backup collection. Before resuming sales, open the till, verify totals, and create a fresh backup in a separate folder. Run `napos --verify-backup FILE` on that new backup with the new recovery key. If it fails, repeat with the previous recovery key. The key that verifies that backup is the active one. If neither verifies it, stop and investigate without replacing files. Secure the previous files in the reported replaced folder, which contains the old key and database. Existing backups remain encrypted under their original key. Make and verify a new backup.

### Check a closed till

Run `napos --health DIR` after closing the till. The command checks an isolated copy without upgrading the database or repairing key permissions. It returns zero for a successful check. Redirect its JSON output to a new support file outside the till folder if needed. Only the status and counts of warnings, errors and critical records in the current application log are exported. Counts do not cover rotated logs, the supervisor or native crash dumps. Never send the till directory.
