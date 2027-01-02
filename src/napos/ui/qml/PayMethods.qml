pragma ComponentBehavior: Bound
import QtQuick

// What opens from Other payment methods: the ways of paying the owner set up, an invoice, and a card that is an exception.
// Every button that takes something is where none was on the panel before it, so a double tap takes nothing.
Item {
    required property Controller app
    id: screen
    property var p: screen.app.pay
    property var o: screen.p.other || ({})
    property var bill: screen.p.invoice || ({})
    property var card: screen.p.giftCard || ({})
    width: 600
    height: 512

    // ----- a card the shop does not usually take -----
    Item {
        visible: screen.p.mode === "exception"
        Rectangle {
            width: 600; height: 268; radius: Theme.radiusMd; color: Theme.dangerSurface; border.color: Theme.danger; border.width: 3
            Label { x: 20; y: 16; font.pixelSize: Theme.fontH2; font.bold: true; color: Theme.danger; text: "Exception: " + screen.p.stagedCard }
            Label {
                x: 20; y: 64; width: 560; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontLg
                text: screen.p.stagedCard + " is not a usual way of paying here. Ask for debit or cash first."
            }
            Label { x: 20; y: 132; font.pixelSize: Theme.fontBody; text: "To take on the terminal" }
            Label { x: 20; y: 156; font.pixelSize: Theme.fontDisplayXl; font.bold: true; text: screen.p.splitAmount }
            Label { x: 20; y: 232; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "It is kept apart from debit in the reports and at Close day." }
        }
        Btn { y: 292; width: 600; height: 80; size: 22; danger: true; text: "Take " + (screen.p.stagedCard || "").toLowerCase() + " this once"; onTapped: screen.app.paying.takeException() }
        Btn { x: 164; y: 444; width: 436; height: 64; size: 20; text: "No, another way"; onTapped: screen.app.paying.cancelCard() }
    }

    // ----- which of the methods the owner set up -----
    Item {
        visible: screen.p.mode === "pick"
        Label { font.pixelSize: Theme.fontHeading; font.bold: true; text: "Which payment method?" }
        Grid {
            y: 44; columns: 2; spacing: 8
            Repeater {
                model: screen.p.mode === "pick" ? (screen.p.others || []) : []
                Btn { required property var modelData; width: 296; height: 80; size: 20; text: modelData.name; onTapped: screen.app.paying.payOther(modelData.key) }
            }
        }
        Btn { y: 444; width: 156; height: 64; text: "Back"; onTapped: screen.app.payMode("others") }
    }

    // ----- vouchers of a fixed value -----
    Item {
        visible: screen.p.mode === "voucher"
        Label { width: 600; font.pixelSize: Theme.fontHeading; font.bold: true; text: (screen.o.name || "") + ", " + (screen.o.value || "") + " each" }
        Row {
            y: 44; spacing: 8
            Btn { width: 72; height: 72; size: 28; text: "\u2212"; enabled: !!screen.o.canLess; onTapped: screen.app.paying.voucherStep(-1) }
            ValueBox { width: 104; height: 72; size: 28; bold: true; text: screen.o.count !== undefined ? String(screen.o.count) : "" }
            Btn { width: 72; height: 72; size: 28; text: "+"; enabled: !!screen.o.canMore; onTapped: screen.app.paying.voucherStep(1) }
        }
        Label { y: 124; width: 264; wrapMode: Text.WordWrap; text: "Type how many, up to " + (screen.o.most !== undefined ? String(screen.o.most) : "") }
        Keypad { app: screen.app; x: 272; y: 44; allowDecimal: false }
    }

    // ----- any amount in another method -----
    Item {
        visible: screen.p.mode === "amount"
        Label { width: 600; font.pixelSize: Theme.fontHeading; font.bold: true; text: screen.o.name || "" }
        Label { y: 44; text: "Amount taken" }
        Label { y: 68; width: 256; font.pixelSize: Theme.fontDisplayMd; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 18; font.bold: true; text: screen.o.typed || "" }
        Keypad { app: screen.app; x: 272; y: 44 }
    }
    Column {
        y: screen.p.mode === "voucher" ? 168 : 140; spacing: 8
        width: 264
        visible: screen.p.mode === "voucher" || screen.p.mode === "amount"
        Label { width: parent.width; wrapMode: Text.WordWrap; text: (screen.o.restricted ? "Goods this may pay for: " : "It may pay up to ") + (screen.o.eligible || "") }
        Label { text: "Pays: " + (screen.o.applied || "") }
        Label { visible: !screen.o.givesChange && screen.p.mode === "voucher"; text: "Given up, no change: " + (screen.o.unused || "") }
        Label { visible: !!screen.o.givesChange; font.bold: true; text: "Change in cash: " + (screen.o.change || "") }
        Label { width: parent.width; wrapMode: Text.WordWrap; font.bold: true; font.pixelSize: screen.p.mode === "amount" ? Theme.fontHeading : Theme.fontH1; text: (screen.o.remaining || "") + " remaining" }
        Label { visible: !!screen.o.problem; width: parent.width; wrapMode: Text.WordWrap; font.bold: true; color: Theme.danger; text: screen.o.problem || "" }
    }
    Row {
        y: 444; spacing: 8
        visible: screen.p.mode === "voucher" || screen.p.mode === "amount"
        Btn { width: 156; height: 64; text: "Back"; onTapped: screen.app.payMode("others") }
        Btn { width: 436; height: 64; primary: true; size: 22; text: screen.o.action || ""; enabled: !!screen.o.ready; reason: screen.o.problem ? "Check amount" : (screen.p.mode === "voucher" ? "Add a voucher" : "Enter an amount"); onTapped: screen.app.paying.acceptOther() }
    }

    // ----- an invoice -----
    Item {
        visible: screen.p.mode === "invoice"
        Label { width: 600; font.pixelSize: Theme.fontHeading; font.bold: true; text: "Invoice for " + (screen.bill.amount || "") }
        Label { y: 32; width: 600; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Owed until the admin marks it as paid." + (screen.bill.remaining ? " " + screen.bill.remaining + " is left to pay now." : "") }
        Row {
            y: 64; spacing: 8
            Btn { width: 392; height: 64; size: 20; selected: !!screen.bill.customer; text: screen.bill.customer ? "For " + screen.bill.customer : "Type the customer's name"; onTapped: screen.app.paying.invoiceTypeCustomer() }
            Btn { width: 200; height: 64; selected: !!screen.bill.note; text: screen.bill.note ? screen.bill.note : "Add a note"; onTapped: screen.app.paying.invoiceTypeNote() }
        }
        Row {
            y: 136; spacing: 8
            Btn {
                width: screen.bill.filter ? 480 : 600; height: 48; size: 16
                selected: !!(screen.bill.filter)
                text: screen.bill.filter ? "Filter: " + screen.bill.filter : "Filter saved customers"
                onTapped: screen.app.paying.invoiceFilterCustomers()
            }
            Btn {
                visible: !!(screen.bill.filter)
                width: 112; height: 48; size: 16
                text: "Reset"
                onTapped: screen.app.paying.invoiceClearFilter()
            }
        }
        Label {
            y: 200; width: 600; wrapMode: Text.WordWrap
            visible: (screen.bill.saved || []).length === 0
            text: screen.bill.filter ? "No matching customers." : "Customers in the directory are listed here."
        }
        Grid {
            y: 192; columns: 2; spacing: 8
            Repeater {
                model: screen.bill.saved || []
                Btn { required property var modelData; width: 296; height: 50; selected: modelData.on; text: modelData.name; onTapped: screen.app.paying.invoiceCustomer(modelData.name) }
            }
        }
        Pager {
            y: 308; barHeight: 48; visible: screen.bill.pages > 1
            page: screen.bill.page || 0
            pages: screen.bill.pages || 1
            onTurned: function(delta) { screen.app.paying.invoiceCustomersTurn(delta) }
        }
        Label {
            y: 360; width: 600; font.pixelSize: Theme.fontSm; color: Theme.textMuted
            text: "Payment terms" + (screen.bill.dueText ? "  \u00b7  " + screen.bill.dueText : "")
        }
        Row {
            y: 382; spacing: 8
            Repeater {
                model: screen.bill.terms || []
                Btn { required property var modelData; width: 144; height: 48; size: 16; selected: modelData.on; text: modelData.label; onTapped: screen.app.paying.invoiceTerm(modelData.key) }
            }
        }
        Btn { y: 444; width: 156; height: 64; text: "Back"; onTapped: screen.app.payMode("others") }
        Btn { x: 164; y: 444; width: 436; height: 64; primary: true; size: 22; enabled: !!screen.bill.customer; text: screen.bill.customer ? "Record invoice " + screen.bill.amount : "Name the customer first"; onTapped: screen.app.paying.acceptInvoice() }
    }

    // ----- gift card / store credit redemption -----
    Item {
        objectName: "payGiftCardView"
        visible: screen.p.mode === "giftcard"
        width: 600
        height: 512

        Rectangle {
            width: 484
            height: 64
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle
            Label {
                x: 14
                y: 10
                font.pixelSize: Theme.fontXs
                font.bold: true
                color: Theme.textMuted
                text: "GIFT CARD CODE"
            }
            Label {
                x: 14
                y: 28
                width: 456
                elide: Text.ElideRight
                font.pixelSize: Theme.fontHeading
                font.bold: true
                color: screen.card.code ? Theme.textPrimary : Theme.textSubtle
                text: screen.card.code || "Scan or enter card code"
            }
        }
        Btn {
            objectName: "payGiftCardEnterCodeBtn"
            x: 492
            y: 0
            width: 108
            height: 64
            size: 16
            text: "Enter code"
            onTapped: screen.app.paying.giftCardPayEnterCode()
        }

        Rectangle {
            objectName: "payGiftCardTypedBox"
            y: 76
            width: 264
            height: 68
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle
            Label {
                x: 14
                y: 10
                font.pixelSize: Theme.fontXs
                font.bold: true
                color: Theme.textMuted
                text: "TYPED AMOUNT"
            }
            Label {
                objectName: "payGiftCardTypedLabel"
                x: 14
                y: 28
                width: 236
                font.pixelSize: Theme.fontHeading
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: 18
                font.bold: true
                color: screen.card.typed ? Theme.textPrimary : Theme.textSubtle
                text: screen.card.typed || "—"
            }
        }

        Rectangle {
            y: 156
            width: 264
            height: 152
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle

            Item {
                x: 14; y: 16; width: 236; height: 28
                Label { anchors.verticalCenter: parent.verticalCenter; font.pixelSize: Theme.fontBodySm; color: Theme.textPrimary; text: "Card balance" }
                Label { anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: Theme.fontBodySm; font.bold: true; text: screen.card.balance || (screen.p.currency && screen.p.currency.zero) || "" }
            }
            Item {
                x: 14; y: 52; width: 236; height: 28
                Label { anchors.verticalCenter: parent.verticalCenter; font.pixelSize: Theme.fontBodySm; color: Theme.textPrimary; text: "Applying to sale" }
                Label { anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: Theme.fontBodySm; font.bold: true; text: screen.card.applying || (screen.p.currency && screen.p.currency.zero) || "" }
            }
            Rectangle { x: 14; y: 94; width: 236; height: 1; color: Theme.borderSubtle }
            Item {
                x: 14; y: 108; width: 236; height: 28
                Label { anchors.verticalCenter: parent.verticalCenter; font.pixelSize: Theme.fontBodySm; color: Theme.textPrimary; text: "Remaining on card" }
                Label { anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: Theme.fontBodySm; font.bold: true; color: Theme.primary; text: screen.card.remaining || (screen.p.currency && screen.p.currency.zero) || "" }
            }
        }

        Label {
            y: 320
            width: 264
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontSm
            font.bold: !!screen.card.problem
            color: screen.card.problem ? Theme.danger : Theme.textMuted
            text: screen.card.problem || "Type a smaller amount to split, or redeem the full balance due."
        }

        Keypad { app: screen.app; x: 272; y: 76; allowDecimal: !!(screen.p.currency && screen.p.currency.allowDecimal) }

        Btn {
            y: 444
            width: 108
            height: 64
            text: "Back"
            onTapped: screen.app.payMode("others")
        }
        Btn {
            objectName: "payGiftCardRedeemBtn"
            x: 116
            y: 444
            width: 484
            height: 64
            primary: true
            size: 20
            enabled: !!screen.card.ready
            reason: screen.card.reason || "Enter a gift card code"
            text: screen.card.action || "Redeem gift card"
            onTapped: screen.app.paying.redeemGiftCard()
        }
    }
}
