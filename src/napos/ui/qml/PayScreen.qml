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
        visible: !p.reversing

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
        Label { id: dueFigure; y: 30; font.pixelSize: 48; font.bold: true; text: p.due }
        Label { x: Math.max(260, dueFigure.width + 16); y: 52; color: "#4a545e"; visible: !p.busy; text: p.rounded }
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
            y: 176
            width: 600
            height: 520
            visible: p.mode === "others" && !p.unsaved

            Rectangle {
                width: 264
                height: 80
                radius: 8
                color: "white"
                border.color: "#c3cad1"
                Label {
                    x: 12
                    y: 10
                    font.pixelSize: 13
                    font.bold: true
                    color: "#4a545e"
                    text: "SPLIT AMOUNT"
                }
                Label {
                    x: 12
                    y: 32
                    width: 240
                    font.pixelSize: 30
                    font.bold: true
                    text: p.splitAmount
                }
            }

            Grid {
                y: 88
                columns: 2
                spacing: 8
                Btn {
                    width: 128
                    height: 108
                    size: 20
                    selected: p.stagedCard === text
                    enabled: p.canStageCard && p.cards[0].ready && !p.busy
                    text: p.cards[0].name
                    onTapped: app.stageCard(text)
                }
                Btn {
                    width: 128
                    height: 108
                    size: 18
                    enabled: !p.busy
                    text: p.voucherName
                    onTapped: app.payMode("voucher")
                }
                Btn {
                    width: 128
                    height: 108
                    size: 20
                    selected: p.stagedCard === text
                    enabled: p.canStageCard && p.cards[1].ready && !p.busy
                    text: p.cards[1].name
                    onTapped: app.stageCard(text)
                }
                Btn { width: 128; height: 108; size: 20; text: "Invoice"; enabled: false }
            }

            Keypad { x: 272; enabled: !p.busy }

            Label {
                y: 328
                width: 600
                wrapMode: Text.WordWrap
                font.pixelSize: 16
                color: p.stagedCard ? "#16202a" : "#4a545e"
                text: p.stagedCard
                    ? "Tap Start " + p.stagedCard + " when you are ready to key " + p.splitAmount + " into the terminal."
                    : "Type a smaller amount to split, or leave blank for the full balance."
            }

            Row {
                y: 440
                spacing: 8
                Btn { width: 156; height: 72; size: 18; text: "Back to cash"; enabled: !p.busy; onTapped: app.payMode("cash") }
                Btn {
                    visible: p.stagedCard !== ""
                    width: 316
                    height: 72
                    primary: true
                    size: 22
                    enabled: p.canStageCard && !p.busy
                    text: "Start " + p.stagedCard + " " + p.splitAmount
                    onTapped: app.startCard()
                }
                Btn {
                    visible: p.stagedCard !== ""
                    width: 112
                    height: 72
                    size: 18
                    enabled: !p.busy
                    text: "Cancel"
                    onTapped: app.cancelCard()
                }
            }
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

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: p.reversing
        property var r: p.reversal
        id: reversal

        Label { width: 600; font.pixelSize: 28; font.bold: true; text: reversal.r.title || "" }
        Label {
            y: 44
            width: 600
            wrapMode: Text.WordWrap
            text: "Do each of these first. Confirming needs the admin passcode, keeps a record and unlocks the basket."
        }
        Column {
            y: 104
            spacing: 8
            Repeater {
                model: reversal.r.rows || []
                Rectangle {
                    width: 600
                    height: 72
                    radius: 8
                    color: "white"
                    border.color: "#c3cad1"
                    Label { x: 12; y: 10; width: 340; font.bold: true; text: modelData.todo }
                    Label { x: 12; y: 38; width: 340; font.pixelSize: 16; color: "#4a545e"; text: modelData.method }
                    Btn {
                        x: 360
                        y: 8
                        width: 232
                        visible: modelData.card
                        selected: modelData.voided
                        text: modelData.voided ? "\u2713 Voided on the terminal" : "I voided it on the terminal"
                        onTapped: app.toggleVoided(modelData.index)
                    }
                }
            }
        }
        Row {
            y: 512
            spacing: 8
            visible: reversal.r.pages > 1
            Btn { width: 196; text: "Previous"; enabled: reversal.r.page > 0; onTapped: app.turnReversal(-1) }
            Label {
                width: 192
                height: 56
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                text: "Page " + (reversal.r.page + 1) + " of " + reversal.r.pages
            }
            Btn { width: 196; text: "Next"; enabled: reversal.r.page + 1 < reversal.r.pages; onTapped: app.turnReversal(1) }
        }
        Label {
            y: 576
            width: 600
            height: 44
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            color: "#a3261b"
            font.bold: true
            text: v.message || (reversal.r.ready ? "" : "Void each card charge on the terminal, then say so beside it.")
        }
        Btn {
            y: 624
            width: 600
            height: 72
            size: 24
            danger: true
            enabled: !!reversal.r.ready
            text: "Confirm reversal"
            onTapped: app.confirmReverse()
        }
    }

    PaymentSummary { x: 616; y: 64 }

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
