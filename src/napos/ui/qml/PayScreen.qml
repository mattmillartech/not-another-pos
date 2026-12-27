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
        Label {
            x: 240
            y: 4
            width: 360
            horizontalAlignment: Text.AlignRight
            font.pixelSize: 15
            color: "#4a545e"
            elide: Text.ElideMiddle
            visible: p.recovered || p.unsaved || p.mode === "card" || p.payments.length > 0
            text: "Checkout " + p.checkout
        }
        Label { y: 30; font.pixelSize: 48; font.bold: true; text: p.due }
        Label { x: 260; y: 52; color: "#4a545e"; visible: !p.busy; text: p.rounded }
        Rectangle {
            x: 260
            y: 40
            width: 340
            height: 36
            radius: 6
            color: "#dbeafe"
            border.color: "#1f3b57"
            visible: p.busy
            Label {
                anchors.centerIn: parent
                font.pixelSize: 16
                font.bold: true
                color: "#1f3b57"
                text: p.busyText || "Saving..."
            }
        }
        Label {
            y: 96
            width: 600
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            visible: p.payments.length > 0
            text: "Taken: " + p.payments.map(function(taken) { return taken.method + " " + taken.amount }).join(", ")
        }

        Label {
            y: 138
            width: 600
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            font.pixelSize: 16
            color: "#a3261b"
            font.bold: true
            text: v.message || (p.mode === "cash" ? p.hint : "")
        }

        Item {
            y: 184
            width: 600
            height: 512
            visible: p.mode === "cash" && !p.unsaved
            Grid {
                columns: 2
                spacing: 8
                Btn { width: 108; height: 72; text: "Exact"; enabled: !p.busy; onTapped: app.quickCash(0) }
                Repeater {
                    model: [500, 1000, 2000, 5000, 10000]
                    Btn { width: 108; height: 72; size: 22; text: "$" + (modelData / 100); enabled: !p.busy; onTapped: app.quickCash(modelData) }
                }
            }
            Keypad { x: 240; enabled: !p.busy }
            Label { y: 336; text: "Received" }
            Label { y: 360; font.pixelSize: 36; text: p.received }
            Label { x: 240; y: 336; text: p.part ? "Part payment" : "Change" }
            Label { x: 240; y: 360; font.pixelSize: 36; font.bold: true; text: p.part ? p.received : p.change }
            Btn { y: 440; width: 224; height: 72; size: 22; text: "Other methods"; enabled: !p.busy; onTapped: app.payMode("others") }
            Btn { x: 240; y: 440; width: 328; height: 72; primary: true; size: 24; text: p.busy ? (p.busyText || "Saving...") : (p.nothingDue ? "Finish: nothing to pay" : "Accept cash"); enabled: p.canAccept && !p.busy; onTapped: app.acceptCash() }
        }

        Item {
            y: 184
            visible: p.mode === "others" && !p.unsaved
            Label { text: "To pay by this method: " + p.splitAmount + "  (type a smaller amount first to split)" }
            Grid {
                y: 40
                columns: 2
                spacing: 8
                Btn { width: 296; height: 80; size: 24; text: "Debit"; enabled: !p.busy; onTapped: app.payMode("card") }
                Btn { width: 296; height: 80; size: 24; text: "Credit"; enabled: false }
                Btn { width: 296; height: 80; size: 24; text: "Invoice"; enabled: false }
                Btn { width: 296; height: 80; size: 24; text: p.voucherName; enabled: !p.busy; onTapped: app.payMode("voucher") }
            }
            Btn { y: 232; width: 296; height: 72; text: "Back to cash"; enabled: !p.busy; onTapped: app.payMode("cash") }
        }

        Item {
            y: 184
            visible: p.mode === "card" && !p.unsaved
            Label { text: "Key this amount into the card terminal" }
            Label { y: 34; font.pixelSize: 72; font.bold: true; text: p.pending }
            Row {
                y: 150
                spacing: 8
                Btn { width: 192; height: 88; size: 24; primary: true; text: "Approved"; enabled: !p.busy; onTapped: app.cardResult("approved") }
                Btn { width: 192; height: 88; size: 24; text: "Not approved"; enabled: !p.busy; onTapped: app.cardResult("declined") }
                Btn { width: 192; height: 88; size: 24; text: "Not sure"; enabled: !p.busy; onTapped: app.cardResult("unsure") }
            }
        }

        Item {
            y: 184
            visible: p.mode === "voucher" && !p.unsaved
            Label { font.pixelSize: 24; font.bold: true; text: p.voucherName + ", " + p.voucherValue + " each" }
            Row {
                y: 44
                spacing: 8
                Btn { width: 88; height: 72; size: 28; text: "\u2212"; enabled: !p.busy; onTapped: app.voucherStep(-1) }
                Btn { width: 120; height: 72; size: 28; text: p.voucherCount; enabled: !p.busy }
                Btn { width: 88; height: 72; size: 28; text: "+"; enabled: !p.busy; onTapped: app.voucherStep(1) }
            }
            Column {
                y: 140
                spacing: 8
                Label { text: "Goods these may pay for: " + p.voucherEligible }
                Label { text: "Pays: " + p.voucherApplied }
                Label { text: "Given up, no change: " + p.voucherUnused }
                Label { font.bold: true; font.pixelSize: 32; text: p.voucherRemaining + " remaining" }
            }
            Btn { y: 300; width: 200; height: 72; text: "Back"; enabled: !p.busy; onTapped: app.payMode("others") }
            Btn { x: 208; y: 300; width: 280; height: 72; primary: true; size: 22; text: "Accept " + p.voucherApplied + " in vouchers"; enabled: p.canVoucher && !p.busy; onTapped: app.acceptVouchers() }
        }
    }

    Cart { x: 616; y: 64 }

    Rectangle {
        x: 8
        y: 256
        width: 600
        height: 224
        radius: 8
        color: "#fff3cd"
        border.color: "#a3261b"
        border.width: 2
        visible: p.unsaved
        Label {
            x: 20
            y: 20
            width: 560
            font.pixelSize: 18
            font.bold: true
            color: "#a3261b"
            elide: Text.ElideMiddle
            text: p.checkText || ("Check checkout " + p.checkout)
        }
        Label {
            x: 20
            y: 54
            width: 560
            font.pixelSize: 20
            color: "#16202a"
            text: "Paid, save uncertain. Give " + p.change + " change."
        }
        Label {
            x: 20
            y: 88
            width: 560
            font.pixelSize: 16
            color: "#4a545e"
            text: "Retry checks whether this checkout already saved."
        }
        Btn {
            x: 20
            y: 132
            width: 560
            height: 72
            primary: true
            size: 24
            enabled: !p.busy
            text: p.busy ? (p.busyText || "Saving...") : "Try saving again"
            onTapped: app.saveAgain()
        }
    }
}
