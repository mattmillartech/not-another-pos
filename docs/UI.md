# Not Another POS screens

The screens for [the design](design.md), laid out for 1024×768 at the till's configured scale. Dimensions include padding. Use 8 px gaps, targets at least 48×48, primary actions at least 64 high, 18 px labels and 36 px totals. Give every list visible paging buttons. No gesture, hover or colour alone carries a command. Keep Back visible. Explain blocked actions beside the control.

## Start

The till opens on a list of clerks. Tap your name (and enter your passcode if one is set) to reach Sell. **Switch clerk** is in the header of Sell. **Admin** is also on the start screen, so the admin can get in when no clerk can. On opening a new day enter the float once. Resume an open day without adding another float. The first set-up creates the admin.

If the till stopped while a sale was being paid, a panel shows **Unfinished checkout**, its clerk, what was taken and any card payment not settled. Only that clerk can sign in until it is settled, with their passcode if one is set. **Admin settles it** does the same with the admin passcode, and the sale is then recorded under the admin. Either way it opens on Pay exactly as it was. **Admin** stays available.

A basket left on screen by **Switch clerk** belongs to the clerk who made it. When another clerk signs in, **Undo** no longer brings anything back. If an admin allowed a price or discount on it, or it has a custom amount while those need the passcode, the till asks for the admin passcode, or **Hold … basket instead** sets it aside for its own clerk and starts an empty one.

## Sell

Use a 56 px header, 8 px gap, 696 px body and 8 px bottom margin. The header shows shop, clerk, overdue backup warning when needed, **Parked** with the held-basket count, **Drawer**, **Switch clerk** and **Admin** at right. Across the body use 8 + 600 + 8 + 400 + 8 px.

- Left column, top down with four gaps: 56 search/scan with a 48 px **Custom amount** button beside it, 56 categories, 464 grid, 56 Previous/Next, 32 status. The grid has four columns of 144 and four rows of 110 with 8 px gaps. Start on Favourites, which shows everything. The other categories are those of the products on sale. When there are more than four, **More** goes through them three at a time. Show optional picture, two-line name and price or **Choose size**. Show tracked stock less basket quantity on the tile or size choice, floored at “0 left”. If a tap, scan or quantity edit exceeds stock, ask **Sell anyway** once per affected item or size per sale, and again after the basket is emptied.
- Tap a piece item once to add one. Tap a variant product then its priced size. A matching size code goes straight to that size. Accept scanner input on the selling screen even after tile taps by restoring lookup focus. Unknown code offers **Add product** through Admin with the code filled in, or **Dismiss**. Never send scans to a quantity, custom amount, label, payment or passcode field.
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

Keep the same columns. On the right, in place of the cart, a **Payment summary** shows the original total and item count, the recorded payments (the newest four, and a total of any earlier ones), any pending card payment and the remaining due. Below it are **Reverse payment**, once something has been taken, and **Back to the sale**, which is off from the first tender or pending card payment until the payments are reversed. The basket is frozen for the same time, and a line says why. Place a 72 px **Other methods** button beside the cash keypad. It opens a split amount, a 2×2 block of 128×108 buttons for Debit, vouchers, Credit and Invoice, and the keypad beside them, with **Back to cash**. Credit and Invoice are not built yet and are off. Default to the balance and allow a smaller split amount. Nothing typed for one way of paying carries over to another.

- Pay opens on Cash with the quick amounts showing: tap **Exact**, a bill, or type the amount; the change shows at once; **Accept cash** completes. Three taps from the basket including Pay. For splits take noncash first, then use Exact for the rounded cash balance. Keep the change visible on the saved screen until **New sale**. That screen lists the first six lines and says how many more there are. With cash rounding on, the large figure is **Cash due**, with the amount before rounding beneath it. While paying, **Back to the sale** sits where **Pay** was and is drawn as a plain button.
- Type any split amount on that panel, then tap the card method. This only selects it: **Cancel** drops it freely. **Start** with the method and amount makes the payment pending and then shows the exact amount to key into the separate terminal (the till starts nothing on it) with **Approved**, **Not approved** and **Not sure**. Keep uncertain payments pending until reconciled. Never suggest tapping again to retry an unknown charge.
- **Voucher → denomination → count**. Show eligible amount, applied amount, unused value with “No change” when applicable, and the remaining amount large. The button names what it takes: **Accept $x in vouchers**. For invoice show the amount and required reference before **Record invoice**.

Cancel an unstarted entry freely. For funds already taken require a documented reversal before changing the basket:

- **Reverse payment** opens a panel in the left column listing every recorded payment, five to a page: cash and vouchers to give back, and the amount of each card charge to void on the terminal. Each card charge has its own **I voided it on the terminal** button. **Confirm reversal**, at the bottom of the left column, stays off until all of them are pressed, and then asks for the admin passcode.
- **Keep payments** takes the exact place of **Reverse payment**, so a double tap cancels.
- All payments on the sale are reversed together. The record is saved first. If it cannot be saved the payments stay. The till then returns to Sell with the basket unlocked.
- A sale paid in full that did not save cannot be reversed here. It says **Paid in full but not saved** and offers another try. A saved sale is refunded instead.

Every payment is saved as it is taken. If it cannot be saved it is not recorded, and the till says to hand the money back or try again. A card payment that cannot be saved does not start. **Admin** is in the header while part of a sale is paid.

After a restart:

- A pending card payment waits for **Approved** or **Not approved**. Check the terminal's record first.
- A part-paid sale can be finished, or cleared with **Reverse payment**.
- A sale paid in full offers **Try saving again** and shows the change that was due. The clerk checks whether it was given.
- If the total no longer adds up to what it was when money was taken, the till shows both and takes nothing more. The sale can only be reversed and rung up again. The same goes for vouchers that would now cover more than the marked items, which an update to how discounts are shared can cause.

At zero due commit once, disable repeat taps and show **Saved** with receipt number. If saving is uncertain show **Check checkout** with its number. On restart resolve pending attempts before selling again. Printer failure offers **Reprint** or **New sale** without repeating payment or opening the drawer again.

## Admin and returns

**Admin → passcode → Products**. Show a distinct ADMIN heading and colour, with **Back to sales** at top right. Keep the clerk and basket intact. Preserve existing line prices and apply edits to new lines. On inactivity lock privileged work and require reauthentication to resume. Keep any pending settlement visible without exposing admin details.

Use the left panel for a searchable list and the right for details. Tabs cover Products, Sales, Payouts, Reports and Settings. A product or size has a **Count stock** switch, the count, **Received** (quantity, optional supplier), **Correct** (new count and reason) and its history. Tap a product, edit name, size or price, then Save. A new product needs name and price only. Codes are optional. **Settings** holds the till-wide tax switch, rates, default rate and price mode, whether custom amounts and cash drawer actions need the admin passcode (both on until switched off), and later cash rounding, payment rules and denominations. Each product has a **Tax** button: default, none, or one rate. Show applicable tax in the sale breakdown. Preview reports and claim sheets before export.

### Product files

**Products → Import CSV** adds and changes products from a file in four steps: choose the file, match its columns (**<** and **>** go through them), look at the preview, commit. It reads this till's own export and the Square and Shopify ones. **Export CSV** writes every product, and **Export template** an example.

- Only matched columns change a product. A blank barcode, short code or tax rate means none (for tax, the default). Any other blank cell leaves the product as it is.
- The preview lists every change to every product. Nothing is written while any row has an error, and a commit saves all rows or none.
- A stock column sets the count: for a counted product the difference is recorded as a correction. Leave the column unmatched when the file is older than the last sales.
- How a counted product is sold (by piece, by weight, or in which unit) cannot change until **Count stock** is off.
- A row with more cells than headers, a barcode or short code that two products would share, and a barcode that a spreadsheet has shortened (5.01E+12) are errors.
- Square's variation and Shopify's options are added to the name. Without a SKU, Square's token or Shopify's handle and options are the key. Shopify rows with only a picture are left out.
- Exported text that a spreadsheet would run as a formula gets an apostrophe in front. Import takes it off.

**Sales → receipt number, recent sales or date → sale → Refund**. Show remaining returnable quantities on the left with minus, quantity keypad, plus and All per line, plus Everything and Clear. On the right show kept total, one **Give back** breakdown by method and whole bill count, and any restriction in plain language. Offer one fewer bill only when the rules allow more money back. Require a reason, then **Review → Confirm refund** once. When a returned item is counted, ask **Put back in stock?** per line, off by default. Reconcile external refunds like card payments. **Correct payment** uses the same sale lookup and a separate before/after review without returning stock. Both actions preserve the original sale.

## Payouts

**Payouts → New**: pick the kind (picker, staff, labourer, supplier), the name (saved names, or add one), then either a saved rate × quantity (fractions, e.g. 7.5 hours) or a typed amount, then paid from **Cash drawer** or **Other**. Review, then **Pay out** once; a cash payout opens the drawer and is listed in the day's cash. For supplier stock choose **Link receipt** or **Receive now** to avoid counting a delivery twice. A wrong payout is reversed by a linked entry, never edited.

## Cash drawer actions

**Drawer** (from Sell or Close day) offers **No-Sale**, **Cash Drop** and **Float Top-Up**, kept apart from payouts. A drop or top-up needs an amount above zero and up to $10,000.00. Each needs a reason, picked from common ones or typed on the on-screen keyboard. Changing from one kind to another clears what was typed.

Confirming asks for the admin passcode, also from the admin screens. The passcode allows that one record and no other, and the lock screen names it. The record is saved before the drawer opens. **Settings** can switch the passcode off (it is on until then), which itself asks for the passcode. A drop larger than the expected cash asks **Record it anyway** first. The result stays on the panel until **Done**, and **Cancel** and **Done** sit over nothing that a second tap could sell, pay or record.

## Close the day

**Reports → Close day**: shows totals per way of paying, refunds, payouts, float top-ups, cash drops, and expected drawer cash (opening float + cash sales + float top-ups − cash refunds − cash payouts − cash drops). Warn when parked baskets remain open so they are resumed or discarded before finishing the day. Type the counted cash; the difference shows. **Save count** lets selling continue. Further drawer activity (including cash sales, cash refunds, no-sale opens, cash drops, and float top-ups) marks the count stale: it is shown as the previous count and no difference is shown until the drawer is counted again. **Finish day** requires a current count and no pending payments, then returns to Start.
