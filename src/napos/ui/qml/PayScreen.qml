import QtQuick

Item {
    property var v: app.view
    property var p: v.pay
    Header { title: "Pay  \u00b7  " + v.clerk }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696

        Label { font.pixelSize: 24; text: p.headline }
        Label { y: 30; font.pixelSize: 48; font.bold: true; text: p.due }
        Label { x: 260; y: 52; color: "#4a545e"; text: p.rounded }
        Label {
            y: 96
            width: 600
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            visible: p.payments.length > 0
            text: "Taken: " + p.payments.map(function(taken) { return taken.method + " " + taken.amount }).join(", ")
        }

        Label {
            y: 146
            width: 600
            wrapMode: Text.WordWrap
            maximumLineCount: 1
            color: "#a3261b"
            font.bold: true
            text: v.message || (p.mode === "cash" ? p.hint : "")
        }

        Item {
            y: 176
            width: 600
            height: 520
            visible: p.mode === "cash"
            Grid {
                columns: 2
                spacing: 8
                Btn { width: 108; height: 72; text: "Exact"; onTapped: app.quickCash(0) }
                Repeater {
                    model: [500, 1000, 2000, 5000, 10000]
                    Btn { width: 108; height: 72; size: 22; text: "$" + (modelData / 100); onTapped: app.quickCash(modelData) }
                }
            }
            Keypad { x: 240 }
            Label { y: 336; text: "Received" }
            Label { y: 360; font.pixelSize: 36; text: p.received }
            Label { x: 240; y: 336; text: p.part ? "Part payment" : "Change" }
            Label { x: 240; y: 360; font.pixelSize: 36; font.bold: true; text: p.part ? p.received : p.change }
            Btn { y: 440; width: 224; height: 72; size: 22; text: "Other methods"; enabled: !v.saving; onTapped: app.payMode("others") }
            Btn { x: 240; y: 440; width: 328; height: 72; primary: true; size: 24; text: p.nothingDue ? "Finish: nothing to pay" : "Accept cash"; enabled: p.canAccept && !v.saving; onTapped: app.acceptCash() }
        }

        Item {
            y: 176
            visible: p.mode === "others"
            Label { text: "To pay by this method: " + p.splitAmount + "  (type a smaller amount first to split)" }
            Grid {
                y: 40
                columns: 2
                spacing: 8
                Btn { width: 296; height: 80; size: 24; text: "Debit"; onTapped: app.payMode("card") }
                Btn { width: 296; height: 80; size: 24; text: "Credit"; enabled: false }
                Btn { width: 296; height: 80; size: 24; text: "Invoice"; enabled: false }
                Btn { width: 296; height: 80; size: 24; text: p.voucherName; onTapped: app.payMode("voucher") }
            }
            Btn { y: 232; width: 296; height: 72; text: "Back to cash"; onTapped: app.payMode("cash") }
        }

        Item {
            y: 176
            visible: p.mode === "card"
            Label { text: "Key this amount into the card terminal" }
            Label { y: 34; font.pixelSize: 72; font.bold: true; text: p.pending }
            Row {
                y: 150
                spacing: 8
                Btn { width: 192; height: 88; size: 24; primary: true; text: "Approved"; enabled: !v.saving; onTapped: app.cardResult("approved") }
                Btn { width: 192; height: 88; size: 24; text: "Not approved"; enabled: !v.saving; onTapped: app.cardResult("declined") }
                Btn { width: 192; height: 88; size: 24; text: "Not sure"; enabled: !v.saving; onTapped: app.cardResult("unsure") }
            }
        }

        Item {
            y: 176
            visible: p.mode === "voucher"
            Label { font.pixelSize: 24; font.bold: true; text: p.voucherName + ", " + p.voucherValue + " each" }
            Row {
                y: 44
                spacing: 8
                Btn { width: 88; height: 72; size: 28; text: "\u2212"; onTapped: app.voucherStep(-1) }
                Btn { width: 120; height: 72; size: 28; text: p.voucherCount }
                Btn { width: 88; height: 72; size: 28; text: "+"; onTapped: app.voucherStep(1) }
            }
            Column {
                y: 140
                spacing: 8
                Label { text: "Goods these may pay for: " + p.voucherEligible }
                Label { text: "Pays: " + p.voucherApplied }
                Label { text: "Given up, no change: " + p.voucherUnused }
                Label { font.bold: true; font.pixelSize: 32; text: p.voucherRemaining + " remaining" }
            }
            Btn { y: 300; width: 200; height: 72; text: "Back"; enabled: !v.saving; onTapped: app.payMode("others") }
            Btn { x: 208; y: 300; width: 280; height: 72; primary: true; size: 22; text: "Accept " + p.voucherApplied + " in vouchers"; enabled: p.canVoucher && !v.saving; onTapped: app.acceptVouchers() }
        }
    }

    Cart { x: 616; y: 64 }

    Btn {
        x: 8
        y: 672
        width: 600
        height: 88
        visible: p.unsaved
        enabled: !v.saving
        primary: true
        size: 24
        text: "Paid but not saved. Give " + p.change + " change. Try saving again"
        onTapped: app.saveAgain()
    }
}
