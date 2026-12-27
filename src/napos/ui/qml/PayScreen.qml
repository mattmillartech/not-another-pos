pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var p: screen.v.pay
    Header { app: screen.app; title: "Pay  \u00b7  " + screen.v.clerk }
    Btn { x: 896; y: 4; width: 120; height: 48; visible: screen.p.canAdmin; text: "Admin"; onTapped: screen.app.go("admin") }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !screen.p.reversing

        Label { font.pixelSize: 24; text: screen.p.headline }
        Label { id: dueFigure; y: 30; width: Math.min(implicitWidth, 340); font.pixelSize: 48; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 24; font.bold: true; text: screen.p.due }
        Label { x: Math.max(260, dueFigure.width + 16); y: 52; width: Math.max(0, 600 - x); fontSizeMode: Text.HorizontalFit; minimumPixelSize: 12; color: "#4a545e"; text: screen.p.rounded }
        Label {
            y: 92
            width: 600
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            visible: screen.p.payments.length > 0
            text: "Taken: " + screen.p.payments.map(function(taken) { return taken.method + " " + taken.amount }).join(", ")
        }

        Label {
            y: 138
            width: 600
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            color: "#a3261b"
            font.bold: true
            text: screen.v.message || (screen.p.mode === "cash" ? screen.p.hint : "")
        }

        Item {
            y: 184
            width: 600
            height: 512
            visible: screen.p.mode === "cash"
            Grid {
                columns: 2
                spacing: 8
                Btn { width: 108; height: 72; text: "Exact"; onTapped: screen.app.quickCash(0) }
                Repeater {
                    model: [500, 1000, 2000, 5000, 10000]
                    Btn { required property var modelData; width: 108; height: 72; size: 22; text: "$" + (modelData / 100); onTapped: screen.app.quickCash(modelData) }
                }
            }
            Keypad { app: screen.app; x: 240 }
            Label { y: 336; text: "Received" }
            Label { y: 360; font.pixelSize: 36; text: screen.p.received }
            Label { x: 240; y: 336; text: screen.p.part ? "Part payment" : "Change" }
            Label { x: 240; y: 360; font.pixelSize: 36; font.bold: true; text: screen.p.part ? screen.p.received : screen.p.change }
            Btn { y: 440; width: 224; height: 72; size: 22; text: "Other methods"; onTapped: screen.app.payMode("others") }
            Btn { x: 240; y: 440; width: 328; height: 72; primary: true; size: 24; text: screen.p.nothingDue ? "Finish: nothing to pay" : "Accept cash"; enabled: screen.p.canAccept; onTapped: screen.app.acceptCash() }
        }

        Item {
            y: 184
            width: 600
            height: 512
            visible: screen.p.mode === "others"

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
                    text: screen.p.splitAmount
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
                    selected: screen.p.stagedCard === text
                    enabled: screen.p.canStageCard && screen.p.cards[0].ready
                    text: screen.p.cards[0].name
                    onTapped: screen.app.stageCard(text)
                }
                Btn {
                    width: 128
                    height: 108
                    size: 18
                    text: screen.p.voucherName
                    onTapped: screen.app.payMode("voucher")
                }
                Btn {
                    width: 128
                    height: 108
                    size: 20
                    selected: screen.p.stagedCard === text
                    enabled: screen.p.canStageCard && screen.p.cards[1].ready
                    text: screen.p.cards[1].name
                    onTapped: screen.app.stageCard(text)
                }
                Btn { width: 128; height: 108; size: 20; text: "Invoice"; enabled: false }
            }

            Keypad { app: screen.app; x: 272 }

            Label {
                y: 328
                width: 600
                wrapMode: Text.WordWrap
                font.pixelSize: 16
                color: screen.p.stagedCard ? "#16202a" : "#4a545e"
                text: screen.p.stagedCard
                    ? "Tap Start " + screen.p.stagedCard + " when you are ready to key " + screen.p.splitAmount + " into the terminal."
                    : "Type a smaller amount to split, or leave blank for the full balance."
            }

            Row {
                y: 440
                spacing: 8
                Btn { width: 156; height: 72; size: 18; text: "Back to cash"; onTapped: screen.app.payMode("cash") }
                Btn {
                    visible: screen.p.stagedCard !== ""
                    width: 316
                    height: 72
                    primary: true
                    size: 22
                    enabled: screen.p.canStageCard
                    text: "Start " + screen.p.stagedCard + " " + screen.p.splitAmount
                    onTapped: screen.app.startCard()
                }
                Btn {
                    visible: screen.p.stagedCard !== ""
                    width: 112
                    height: 72
                    size: 18
                    text: "Cancel"
                    onTapped: screen.app.cancelCard()
                }
            }
        }

        Item {
            y: 184
            visible: screen.p.mode === "card"
            Label { text: "Key this amount into the card terminal" }
            Label { y: 34; font.pixelSize: 72; font.bold: true; text: screen.p.pending }
            Row {
                y: 150
                spacing: 8
                Btn { width: 192; height: 88; size: 24; primary: true; text: "Approved"; onTapped: screen.app.cardResult("approved") }
                Btn { width: 192; height: 88; size: 24; text: "Not approved"; onTapped: screen.app.cardResult("declined") }
                Btn { width: 192; height: 88; size: 24; text: "Not sure"; onTapped: screen.app.cardResult("unsure") }
            }
        }

        Item {
            y: 184
            visible: screen.p.mode === "voucher"
            Label { font.pixelSize: 24; font.bold: true; text: screen.p.voucherName + ", " + screen.p.voucherValue + " each" }
            Row {
                y: 44
                spacing: 8
                Btn { width: 88; height: 72; size: 28; text: "\u2212"; onTapped: screen.app.voucherStep(-1) }
                Btn { width: 120; height: 72; size: 28; text: screen.p.voucherCount }
                Btn { width: 88; height: 72; size: 28; text: "+"; onTapped: screen.app.voucherStep(1) }
            }
            Column {
                y: 140
                spacing: 8
                Label { text: "Goods these may pay for: " + screen.p.voucherEligible }
                Label { text: "Pays: " + screen.p.voucherApplied }
                Label { text: "Given up, no change: " + screen.p.voucherUnused }
                Label { font.bold: true; font.pixelSize: 32; text: screen.p.voucherRemaining + " remaining" }
            }
            Btn { y: 300; width: 200; height: 72; text: "Back"; onTapped: screen.app.payMode("others") }
            Btn { x: 208; y: 300; width: 280; height: 72; primary: true; size: 22; text: "Accept " + screen.p.voucherApplied + " in vouchers"; enabled: screen.p.canVoucher; onTapped: screen.app.acceptVouchers() }
        }
    }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: screen.p.reversing
        property var r: screen.p.reversal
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
                    id: reversalRow
                    required property var modelData
                    width: 600
                    height: 72
                    radius: 8
                    color: "white"
                    border.color: "#c3cad1"
                    Label { x: 12; y: 10; width: 340; font.bold: true; text: reversalRow.modelData.todo }
                    Label { x: 12; y: 38; width: 340; font.pixelSize: 16; color: "#4a545e"; text: reversalRow.modelData.method }
                    Btn {
                        x: 360
                        y: 8
                        width: 232
                        visible: reversalRow.modelData.card
                        selected: reversalRow.modelData.voided
                        text: reversalRow.modelData.voided ? "\u2713 Voided on the terminal" : "I voided it on the terminal"
                        onTapped: screen.app.toggleVoided(reversalRow.modelData.index)
                    }
                }
            }
        }
        Row {
            y: 512
            spacing: 8
            visible: reversal.r.pages > 1
            Btn { width: 196; text: "Previous"; enabled: reversal.r.page > 0; onTapped: screen.app.turnReversal(-1) }
            Label {
                width: 192
                height: 56
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                text: "Page " + (reversal.r.page + 1) + " of " + reversal.r.pages
            }
            Btn { width: 196; text: "Next"; enabled: reversal.r.page + 1 < reversal.r.pages; onTapped: screen.app.turnReversal(1) }
        }
        Label {
            y: 576
            width: 600
            height: 44
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            color: "#a3261b"
            font.bold: true
            text: screen.v.message || (reversal.r.ready ? "" : "Void each card charge on the terminal, then say so beside it.")
        }
        Btn {
            y: 624
            width: 600
            height: 72
            size: 24
            danger: true
            enabled: !!reversal.r.ready
            text: "Confirm reversal"
            onTapped: screen.app.confirmReverse()
        }
    }

    PaymentSummary { app: screen.app; x: 616; y: 64 }

    Btn {
        x: 8
        y: 672
        width: 600
        height: 88
        visible: screen.p.unsaved
        primary: true
        size: 24
        text: "Paid but not saved. Give " + screen.p.change + " change. Try saving again"
        onTapped: screen.app.saveAgain()
    }
}
