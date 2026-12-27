# Not Another POS screens

The screens for [the design](design.md), laid out for 1024×768 at the till's configured scale. Dimensions include padding. Use 8 px gaps, targets at least 48×48, primary actions at least 64 high, 18 px labels and 36 px totals. Give every list visible paging buttons. No gesture, hover or colour alone carries a command. Errors and warnings are red, and what went well is green. The [pictures](screens) are made by scripts/screenshots.py. Keep Back visible. Explain blocked actions beside the control.

## Start

The till opens on a list of clerks. Tap your name (and enter your passcode if one is set) to reach Sell. **Switch clerk** is in the header of Sell. **Admin** is also on the start screen, so the admin can get in when no clerk can. A new day's float is what was counted at the last close, so opening asks nothing. The very first start shows **Setup** instead: the recovery key to write down, a button to say so, and the admin passcode typed twice. It comes back at each start until all of that is done, and the till sells nothing before.

If the till stopped while a sale was being paid, a panel shows **Unfinished checkout**, its clerk, what was taken and any card payment not settled. Only that clerk can sign in until it is settled, with their passcode if one is set. **Admin settles it** does the same with the admin passcode, and the sale is then recorded under the admin. Either way it opens on Pay exactly as it was. **Admin** stays available.

A basket left on screen by **Switch clerk** belongs to the clerk who made it. When another clerk signs in, **Undo** no longer brings anything back. If an admin allowed a price or discount on it, or it has a custom amount while those need the passcode, the till asks for the admin passcode, or **Hold … basket instead** sets it aside for its own clerk and starts an empty one.

## Sell

Use a 56 px header, 8 px gap, 696 px body and 8 px bottom margin. The header shows shop, clerk, overdue backup warning when needed, **Parked** with the held-basket count, **Drawer**, **Switch clerk** and **Admin** at right. Across the body use 8 + 600 + 8 + 400 + 8 px.

- Left column, top down with four gaps: 56 scan field with **Search** and a 48 px **Custom amount** button beside it, 56 categories, 464 grid, 56 Previous/Next, 32 status. The grid has four columns of 144 and four rows of 110 with 8 px gaps. Start on Favourites, which shows everything. The other categories are those of the products on sale. When there are more than four, **More** goes through them three at a time. Show optional picture, two-line name and price or **Choose size**. Show tracked stock less basket quantity on the tile or size choice, floored at “0 left”. If a tap, scan or quantity edit exceeds stock, ask **Sell anyway** once per affected item or size per sale, and again after the basket is emptied.
- Tap a piece item once to add one. Tap a variant product then its priced size. A matching size code goes straight to that size. Accept scanner input on the selling screen even after tile taps by restoring lookup focus. A scanned barcode or short code adds that product as a tap does. An unknown or hidden one adds nothing and says so. For an unknown one, **Add product** opens a new product with the code filled in, and **Existing product** gives the code to one picked from the list, replacing the barcode it had. Both need the admin passcode and keep the basket. **Dismiss** goes back to the tiles. **Search** opens the on-screen keyboard and narrows the tiles to the names and codes with that text, until one is added or **Show all** is tapped. A scan while a panel is open, on Pay or on the saved screen adds nothing and says what to do first. The scan box warns only when a scanner that can report it is unplugged; a till without one shows no warning. Never send scans to a quantity, custom amount, label, payment or passcode field.
- Right column: 416 cart, 8 gap, 56 paging/Undo, 8 gap, 208 footer. Four 98 px rows with gaps. With more than four lines, show which lines are in view beside the total. Put name, size, unit price, any line markdown and line total above a 48 px control row with minus, quantity, plus and Remove. Keep the newest line visible. Tapping quantity opens the line detail sheet with quantity entry and **Discount item**. **Discount item** asks for a discount code or admin passcode without signing out the clerk or disturbing the basket, lets the clerk pick **Percent off**, **Amount off**, or **Set price** on the keypad with a live line-total and tax preview, and leaves the catalogue price untouched. With a discount on the whole sale the preview also shows the new sale total. Set price is for the admin only: a code never replaces such a price, and raising the quantity on that line asks for the admin again. A code for a fixed amount works once per sale, on one line or on the whole sale. A custom amount has **Discount item** in its own row. Undo restores a removed line, cleared basket or line-discount edit until the next basket change or payment, but never a price the admin set that has since been taken off or changed.
- Footer: 64 subtotal/discount/total (a total of $10,000.00 or more is set smaller so it clears the text beside it), 8 gap, 64 **Clear**, **Hold** and **Discount**, 8 gap, 64 **Pay** with amount. **Hold** sets an unpaid basket aside in one tap. It is off for an empty or part-paid basket and while a weight, quantity or custom amount is being typed. **Pay** is off while a weight, quantity or custom amount is being typed. Whole-sale **Discount** asks for admin or a discount code, applies after any per-line discounts and before tax, and previews the new total. A whole-sale discount that an admin allowed is for the basket as it was: adding an item, changing a quantity or weight, or removing a line takes it off and says so, and the admin is asked again. **Undo** of a removal brings back both the line and the discount. One given with a code stays on. Disable Pay on an empty basket.

### Parked baskets

**Parked** in the header shows how many are held. It opens a paged list in the left panel: hold number and note, time, units, clerk, total, discounts, **Resume**, **Note** and **Discard**. **Keep it** takes the exact place of **Discard**, so a double tap keeps the basket. A basket held on an earlier day is marked, and so is one that was on screen when the till stopped.

- **Resume** holds the basket on screen first, in the same step. If it fails, neither basket changes.
- A resumed basket stays saved, as it was when held, until its sale is saved, it is held again or it is cleared. If the till stops, it is back in the list. Changes made after resuming are kept only by holding it again, which keeps its number and note.
- Lines keep the price, tax, discounts and weights they were held with. A discount whose code has been removed or changed comes off. If another clerk resumes a basket with a discount or price that an admin allowed, or with a custom amount while those need the passcode, the till asks for the admin passcode. Vouchers go by the mark each product has now, not the one it was held with.
- After resuming, a notice lists first where the basket that was on screen went and the items past their stock count, then what came off, any price, tax or voucher mark that has changed, items now sold another way (by piece or by weight) and items no longer in the catalogue. A long list has pages. Choose **Carry on** (**Sell anyway** when stock is short) or **Hold it again**.

## Enter a value

Replace the left panel and retain the cart. Use a 3×4 keypad with 104×72 keys, decimal point when allowed and backspace. Show the unit, entered value, calculated line total and **Add $x** or **Replace $x**. Accept up to three decimal places for quantity, two for money. Reject invalid entries. Allow zero for counts and floats. Require positive sale quantities and custom amounts. Piece steppers move by one, stopping short of a negative result. For weighed lines replace steppers with **Reweigh** and **Type**.

For a weighed item open the live reading or manual keypad if no scale is configured, preloading any product default tare. The live reading follows the scale several times a second. Show gross weight, active tare weight with its source (**Preset**, **Scale**, **Manual**, or **None**), and net weight before **Add**. Offer **Tare** (when a scale is connected) to capture a fresh, stable, positive reading, **Type tare** to enter a manual tare up to three decimal places, and **Clear tare** to reset tare to zero. In scale mode enable **Add** only for a fresh, stable, positive reading in the correct unit whose gross weight exceeds the active tare. Check again on tap, and refuse **Add** if the weight is no longer the one shown. Show the fault beside **Add** and **Type weight** when permitted. Allow clerks to type a positive weight or manual tare by default; **Settings** can require an admin passcode for manual weight or manual tare entry when a scale is connected. Label typed lines **Typed** in the cart and reports. For tared lines show gross, tare and net weight in the cart, on receipts and on refunds. A typed weight is the gross weight, container included, whenever a tare is set, and the screen says so. A refund takes the net weight. Clear the previous reading and any live or manual tare override after **Add**, **Cancel** or switching modes, and go back to the tare of the product or of the line being weighed again. For a **Custom amount**, open the 3×4 money keypad with the cart visible and **Pay** disabled, an optional label defaulting to **Custom amount**, a **Tax** toggle using the till default, and **Add $x**. Each custom amount needs the admin passcode unless the owner switches that off in Settings. The most for one is $1,000.00; above that say so and keep **Add** off. Use the text keyboard for search, names, labels and free text, keeping the field and Save visible.

## Pay

Keep the same columns. On the right, in place of the cart, a **Payment summary** shows the original total and item count, the recorded payments (the newest four, and a total of any earlier ones), any pending card payment and the remaining due. Below it are **Reverse payment**, once something has been taken, and **Back to the sale**, which is off from the first tender or pending card payment until the payments are reversed. The basket is frozen for the same time, and a line says why. Place a 72 px **Other payment methods** button beside the cash keypad. It opens a split amount, a 2×2 block of 128×108 buttons for Debit, the methods the owner set up, Credit and Invoice, and the keypad beside them, with **Back to cash**. The second button has the name of the one method there is, or opens a list of up to eight. Default to the balance and allow a smaller split amount. Nothing typed for one way of paying carries over to another.

- Pay opens on Cash with the quick amounts showing: tap **Exact**, a bill, or type the amount; the change shows at once; **Accept cash** completes. Three taps from the basket including Pay. For splits take noncash first, then use Exact for the rounded cash balance. Keep the change visible on the saved screen until **New sale**. That screen lists the first six lines and says how many more there are. With cash rounding on, the large figure is **Cash due**, with the amount before rounding beneath it. While paying, **Back to the sale** sits where **Pay** was and is drawn as a plain button.
- Type any split amount on that panel, then tap the card method. This only selects it: **Cancel** drops it freely. **Start** with the method and amount makes the payment pending and then shows the exact amount to key into the separate terminal (the till starts nothing on it) with **Approved**, **Not approved** and **Not sure**. Keep uncertain payments pending until reconciled. Never suggest tapping again to retry an unknown charge.
- **Credit** goes the same way, after a red panel that says **Exception: Credit** and shows the amount. **Take credit this once** starts it. A second tap on **Start** falls on **No, another way**.
- **Vouchers** of one value are counted with minus and plus. Show what they may pay for, what they pay, the unused value with “no change” or the change to give, and the remaining amount large. The button names what it takes: **Accept $x in vouchers**. Plus stops at as many as it takes to cover what they may pay for, since one more would pay for nothing. A method for **any amount** has a keypad, and takes all that is due when nothing is typed. One that gives no change takes no more than it may pay. Change above $100.00 asks for the admin passcode, which allows that one payment, and there is never more than $10,000.00 of it. Change for cash has no such limit. Say beside the button why a method cannot pay, such as when nothing is marked for it or another programme has paid.
- **Invoice** shows the amount, which is the split amount or all that is due. Pick a customer who had an invoice before or type the name, add a note if wanted, then **Record invoice $x**, which is off until there is a name. A sale has one invoice at most. The saved screen and the receipt say who owes it. Cash and other payments can cover the rest.

Cancel an unstarted entry freely. For funds already taken require a documented reversal before changing the basket:

- **Reverse payment** opens a panel in the left column listing every recorded payment, five to a page: cash and vouchers to give back, and the amount of each card charge to void on the terminal. A payment on an invoice needs nothing done: no invoice is made before the sale is saved. Each card charge has its own **I voided it on the terminal** button. **Confirm reversal**, at the bottom of the left column, stays off until all of them are pressed, and then asks for the admin passcode.
- **Keep payments** takes the exact place of **Reverse payment**, so a double tap cancels.
- All payments on the sale are reversed together. The record is saved first. If it cannot be saved the payments stay. The till then returns to Sell with the basket unlocked.
- A sale paid in full that did not save cannot be reversed here. It says **Paid in full but not saved** and offers another try. A saved sale is refunded instead.

Every payment is saved as it is taken. If it cannot be saved it is not recorded, and the till says to hand the money back or try again. A card payment that cannot be saved does not start. **Admin** is in the header while part of a sale is paid.

After a restart:

- A pending card payment waits for **Approved** or **Not approved**. Check the terminal's record first.
- A part-paid sale can be finished, or cleared with **Reverse payment**.
- A sale paid in full offers **Try saving again** and shows the change that was due. The clerk checks whether it was given.
- If the total no longer adds up to what it was when money was taken, the till shows both and takes nothing more. The sale can only be reversed and rung up again. The same goes for vouchers that would now cover more than the marked items, which an update to how discounts are shared can cause.

At zero due commit once, disable repeat taps and show **Saved** with receipt number. If saving is uncertain show **Check checkout** with its number. On restart resolve pending attempts before selling again. A sale that took cash opens the drawer once, after it is saved. So does a refund or a reversal that gives cash back. Printer failure offers **Reprint receipt** or **New sale** without repeating payment or opening the drawer again. A reprint is marked as one. The button is there only when the till has a printer.

## Admin and returns

**Admin → passcode → Products**. Show a distinct ADMIN heading and colour, with **Back to sales** at top right and, in every section but Products, a button beside it that leads back to **Admin** without locking. Keep the clerk and basket intact. Preserve existing line prices and apply edits to new lines. On inactivity lock privileged work and require reauthentication to resume. Keep any pending settlement visible without exposing admin details.

Use the left panel for a searchable list and the right for details. Tabs cover Products, Sales, Invoices, Payouts, Reports and Settings. A product or size has a **Count stock** switch, the count, **Received** (quantity, optional supplier), **Correct** (new count and reason) and its history. Tap a product, edit name, size or price, then Save. A new product needs name and price only. Codes are optional. **Barcode** takes a scan or typing, says when another product has that code, and saves only on **OK**. **Settings** holds the till-wide tax switch, rates, default rate and price mode, whether custom amounts and cash drawer actions need the admin passcode (both on until switched off), and later cash rounding. **Other payment methods** at the top opens the list described below. **Printer, drawer and scale** (in a trial) opens a screen where a tap on a button goes to the next choice: the printer and its paper width, **Print a test slip**, whether a drawer is plugged into the printer, the scale's port and speed, what the scale reads now, and whether new weighed items are priced per kg or lb. The voucher button of a product says whether the one method for marked products may pay for it, and changes it. When there are more such methods it opens a list of them, which stays open while you go from product to product. Each product has a **Tax** button: default, none, or one rate. Show applicable tax in the sale breakdown. Preview reports and claim sheets before export.

### Product files

**Products → Import CSV** adds and changes products from a file in four steps: choose the file, match its columns (**<** and **>** go through them), look at the preview, commit. It reads this till's own export and the Square and Shopify ones. **Export CSV** writes every product, and **Export template** an example.

- Only matched columns change a product. A blank barcode, short code or tax rate means none (for tax, the default). Any other blank cell leaves the product as it is.
- The preview lists every change to every product. Nothing is written while any row has an error, and a commit saves all rows or none.
- A stock column sets the count: for a counted product the difference is recorded as a correction. Leave the column unmatched when the file is older than the last sales.
- The **voucher_ok** column holds the names of the methods for marked products that may pay for the product, with semicolons between them. **yes** means all of them and **no** means none. A name this till does not have is an error.
- How a counted product is sold (by piece, by weight, or in which unit) cannot change until **Count stock** is off.
- A row with more cells than headers, a barcode or short code that two products would share, and a barcode that a spreadsheet has shortened (5.01E+12) are errors.
- Square's variation and Shopify's options are added to the name. Without a SKU, Square's token or Shopify's handle and options are the key. Shopify rows with only a picture are left out.
- Exported text that a spreadsheet would run as a formula gets an apostrophe in front. Import takes it off.

**Sales → receipt number, recent sales or date → sale → Refund**. Show remaining returnable quantities on the left with minus, quantity keypad, plus and All per line, plus Everything and Clear. On the right show kept total, one **Give back** breakdown by method and whole bill count, and any restriction in plain language. Offer one fewer bill only when the rules allow more money back. Select the returned items, pick a reason, tap **Review**, then tap **Confirm refund** once. **Confirm refund** commits the refund immediately in one step, preserving the original sale, and opens the saved handover screen (**Refund saved. Give back:**) with the amounts to return. There is no pending card-refund reconciliation step: enter any shown card refund amount on the standalone terminal. When a returned item is counted, ask **Put back in stock?** per line, off by default. A cash refund on a till with no drawer connected says to open it with its key. Post-sale payment correction is not yet implemented; to fix a wrong payment method on an unfinished checkout before saving, use **Reverse payment**.

While an invoice is owed, a refund takes its part off the invoice. Once it is paid, the refund gives that money back the way it came, or as cash.

## Other payment methods

**Admin → Settings → Other payment methods** lists the ones the owner set up on the left, and the rules of the one tapped on the right. The demo has a made-up voucher. A new till has none.

- **New payment method** asks for a name of up to 24 letters. It starts switched off, for any amount and with no other rule: set the rules, then **Tap to use it**. Up to eight can be in use.
- **Vouchers of one value** or **Any amount**.
- **Pays only for marked products**. The line under it says how many are marked. It is then always refunded in the same method and gives no change.
- **Refunded only in this method**. When off, a refund gives its worth back as cash.
- **Gives change in cash**. Vouchers that are refunded only as vouchers cannot, since a whole voucher could not go back.
- A rule that another one settles is off, with the reason under it.
- **Rename** and switching off lose nothing. Past sales, a sale being paid and the claim sheet keep the rules each payment was taken under, and show the present name. A held basket is paid by the rules of the day it is paid.

## Invoices

**Admin → Invoices** has two lists, **Unpaid** and **Paid**, newest first, with all that is owed at the top right. An invoice has the number of its sale. Tap one for its customer, note, amount, what was returned and how it was paid.

- **Mark as paid** asks how: cash, debit, credit, cheque, bank transfer or another way, with an optional note such as a cheque number. It is for the whole amount owed. It asks for the admin passcode, which allows that one record. Cash is rounded to the smallest coin in use and opens the drawer; nothing else touches the drawer.
- **This was not paid** undoes a mistake. It needs a reason and the passcode, and adds an entry with the opposite amount, so the invoice is owed again. It is not offered once a refund has given back money that came in for the invoice.
- An invoice whose goods all came back before it was paid is in the second list as **Returned**.

## Payouts

**Admin → Payouts** has five tabs: **Pay out**, **History**, **Payees**, **Kinds** and **Rates**.

- **Pay out**: pick the kind (such as pickers, staff, labourers or suppliers) and the name, or **Add a payee**. Then tap a saved rate and type the quantity (fractions, e.g. 7.5 hours), or **Type an amount**. The right side keeps who, how much, **Cash drawer** or **Other**, and an optional note. Cash is rounded to the smallest coin in use, with the amount before rounding beside it.
- For a kind that brings stock, **Stock that came with it** offers **Receive now**, which adds counted products to stock as the payout is saved, and **Link receipt** for stock already received, so a delivery is counted once. A receipt can go with only one payout that stands.
- **Review** shows it all, and warns when it is more cash than the drawer should hold. **Pay out** asks for the admin passcode, which allows that one payout and no other. The payout is saved before the drawer opens, or the till says to use the key. **Pay out**, the passcode's **OK** and **Done** lie apart, so a double tap neither pays twice nor hides the result.
- **History** lists a day, a week from Monday or a month, newest first, with cash and other totals per payee to copy into the books. Tap a payout for all of it and **Reverse this payout**: that needs a reason and the passcode, and adds a linked entry with the opposite amount on the day it is made. Stock stays as it is. A payout is never edited, and is reversed once.
- **Payees**, **Kinds** and **Rates** are the owner's to set up. A rate is an amount per unit, for everyone or for one kind. Switch one off to stop offering it. Payouts already made keep the names and rates they were made with. A new till has none of them.

One payout is at most $10,000.00 from the drawer and $100,000.00 any other way.

## Cash drawer actions

**Drawer** (from Sell or Close day) offers **No-Sale**, **Cash Drop** and **Float Top-Up**, kept apart from payouts. A drop or top-up needs an amount above zero and up to $10,000.00. Each needs a reason, picked from common ones or typed on the on-screen keyboard. Changing from one kind to another clears what was typed.

Confirming asks for the admin passcode, also from the admin screens. The passcode allows that one record and no other, and the lock screen names it. The record is saved before the drawer opens. **Settings** can switch the passcode off (it is on until then), which itself asks for the passcode. A drop larger than the expected cash asks **Record it anyway** first. The result stays on the panel until **Done**, and **Cancel** and **Done** sit over nothing that a second tap could sell, pay or record.

## Reports

**Admin → Reports** has four tabs: **Sales**, **Voucher claim**, **Payouts** and **Close day**. Choose what to show, then **Show report**, then **Export CSV**.

- **Which days**: today, yesterday, this or last week (from Monday), this or last month, since the last close, or any dates, stepped by day or month. **Since last close** takes in exactly the records that Close day does, and **Day closed before** goes back through the days already closed.
- **One row for each** product, category, way of paying, day or clerk. **Columns** switches each column on or off:
  - Quantity is what was sold less what came back, with pieces and each unit of weight apart.
  - Gross is the shelf price times the quantity. Net is gross less discounts and refunds. All of these are before tax, also where prices include it.
  - Tax is what was charged less what was given back. Total is net plus tax.
- By way of paying the columns are payments, taken, given back and kept, the same amounts as in Close day. A sale paid two ways has no discount or tax of its own for each, so those columns are not offered.
- What came in for invoices has lines of its own under the report, by how it was paid. It is in no total: the sale is in the report of the day it was made. Change given in cash for a voucher or certificate is taken off cash and added to what that method took.
- A refund counts on the day it was made, under the clerk who made it, and by the way the money went back.
- Under the total, the report goes from the goods to the money: cash rounding, voucher value given up on refunds, and what was taken less given back, with each way of paying. Eight amounts show at once, and **More** turns to the rest. A payment reversed before its sale was finished is in no total, and a line says how many there were. If the records ever disagree, the report says so in red.
- Under a weighed product, small print shows how much of the weight was typed and how much came from the scale. A custom amount is listed as **Custom amount** with its label.
- **Saved layouts** keeps the days, rows and columns under a name. Tap one to have it again. **Save changes**, **Save as a new layout** and **Delete this layout** work on them. **Keep it** takes the exact place of **Delete this layout**, so a double tap keeps the layout.
- **Voucher claim** lists every voucher payment with its receipt number, count and face value, how much of that was used and how much was not, then the vouchers handed back. The total to claim is the count and face value left.
- **Payouts** has one row per payee or per payout, less what was reversed.
- **Export CSV** asks for a folder, as product files do, and never replaces a file. The file has headings, rows and the total first, then the lines under the total, the days and when it was made. Weights typed and from the scale have columns of their own. Amounts are plain numbers, a reversed payout has its quantity below zero as well as its amounts, and text that a spreadsheet would run as a formula gets an apostrophe in front. The file is not encrypted.

**Show report**, **Export CSV** and **Save here** have nothing that acts under a second tap. The demo's Close day starts from made-up takings that no sale stands behind, and its report since the last close says so.

## Close the day

**Reports → Close day**: shows totals per way of paying, refunds, invoices paid and how, payouts, float top-ups, cash drops, and expected drawer cash (opening float + cash sales + invoices paid in cash + float top-ups − cash refunds − cash payouts − cash drops). Warn when parked baskets remain open. They can be resumed or discarded first; any left stay held after the close. Type the counted cash; the difference shows, in words: over or short. **Save count** lets selling continue. Further drawer activity (including cash sales, change for a voucher, cash refunds, invoices paid in cash, no-sale opens, cash drops, and float top-ups) marks the count stale: it is shown as the previous count and no difference is shown until the drawer is counted again. **Finish day** requires a current count and no checkout that has taken money and is not finished. It records the admin who closed, returns to Start, and the next day starts with the counted cash as its float.
