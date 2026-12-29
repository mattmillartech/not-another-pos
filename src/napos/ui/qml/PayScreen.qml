import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var p: v.pay
    Header { app: componentRoot.app; title: "Pay  \u00b7  " + v.clerk }
    Btn { x: 896; y: 4; width: 120; height: 48; visible: p.canAdmin; text: "Admin"; onTapped: componentRoot.app.go("admin_home") }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !p.reversing

        Label { font.pixelSize: Theme.fontHeading; text: p.headline }
        Label { id: dueFigure; y: 30; width: Math.min(implicitWidth, 340); font.pixelSize: Theme.fontDisplayLg; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 24; font.bold: true; text: p.due }
        Label { x: Math.max(260, dueFigure.width + 16); y: 52; width: Math.max(0, 600 - x); fontSizeMode: Text.HorizontalFit; minimumPixelSize: 12; color: Theme.textMuted; text: p.rounded }
        Label {
            y: 92
            width: 600
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            visible: p.payments.length > 0
            text: "Taken: " + p.payments.map(function(taken) { return taken.method + " " + taken.amount }).join(", ")
        }

        Label {
            objectName: "payMessageBanner"
            y: 138
            width: 600
            height: 44
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
            color: Theme.danger
            font.bold: true
            text: v.message || (p.mode === "cash" ? p.hint : p.mode === "others" ? p.splitError : "")
        }

        Item {
            objectName: "payCashView"
            y: 184
            width: 600
            height: 512
            visible: !p.unsaved && p.mode === "cash"
            Grid {
                columns: 2
                spacing: 8
                Btn { width: 108; height: 72; text: "Exact"; onTapped: componentRoot.app.quickCash(0) }
                Repeater {
                    model: [500, 1000, 2000, 5000, 10000]
                    Btn { width: 108; height: 72; size: 22; text: "$" + (modelData / 100); onTapped: componentRoot.app.quickCash(modelData) }
                }
            }
            Keypad { app: componentRoot.app; x: 240 }
            Label { y: 336; text: "Received" }
            Label { y: 360; font.pixelSize: Theme.fontDisplaySm; text: p.received }
            Label { objectName: "payCashRightTitle"; x: 240; y: 336; text: p.part ? "Remaining due" : "Change" }
            Label { objectName: "payCashRightValue"; x: 240; y: 360; font.pixelSize: Theme.fontDisplaySm; font.bold: true; text: p.part ? p.partRemaining : p.change }
            Btn { objectName: "payOtherMethodsBtn"; y: 444; width: 224; height: 64; size: 20; text: "Other payment methods"; onTapped: componentRoot.app.payMode("others") }
            Btn { objectName: "payAcceptCashBtn"; x: 240; y: 444; width: 360; height: 64; primary: true; size: 24; text: p.nothingDue ? "Finish: nothing to pay" : p.zeroCashDue ? "Finish: $0.00 cash due" : "Accept cash"; enabled: p.canAccept; reason: p.hint ? "Check cash amount" : "Enter cash amount"; onTapped: componentRoot.app.acceptCash() }
        }

        Item {
            objectName: "payOthersView"
            y: 184
            width: 600
            height: 512
            visible: !p.unsaved && p.mode === "others"

            Rectangle {
                objectName: "paySplitBox"
                width: 264
                height: 80
                radius: Theme.radiusMd
                color: p.splitValid ? Theme.surface : Theme.dangerSurface
                border.color: p.splitValid ? Theme.borderSubtle : Theme.danger
                border.width: p.splitValid ? 1 : 2
                Label {
                    x: 12
                    y: 10
                    font.pixelSize: Theme.fontXs
                    font.bold: true
                    color: p.splitValid ? Theme.textMuted : Theme.danger
                    text: "SPLIT AMOUNT"
                }
                Label {
                    objectName: "paySplitAmountLabel"
                    x: 12
                    y: 32
                    width: 240
                    font.pixelSize: Theme.fontH2
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: Theme.fontBody
                    font.bold: true
                    color: p.splitValid ? Theme.textPrimary : Theme.danger
                    text: p.splitAmount
                }
            }

            Grid {
                y: 88
                columns: 2
                spacing: 8
                Btn {
                    objectName: "payDebitBtn"
                    width: 128
                    height: 108
                    size: 20
                    selected: p.stagedCard === text
                    enabled: p.canStageCard && p.splitValid
                    reason: !p.canStageCard ? "Nothing due" : "Check split amount"
                    text: p.cards[0]
                    onTapped: componentRoot.app.paying.stageCard(text)
                }
                Btn {
                    width: 128
                    height: 108
                    size: 18
                    enabled: p.canStageCard && p.others.length > 0
                    text: p.othersText
                    onTapped: componentRoot.app.paying.payOther("")
                }
                Btn {
                    objectName: "payCreditBtn"
                    width: 128
                    height: 108
                    size: 20
                    selected: p.stagedCard === text
                    enabled: p.canStageCard && p.splitValid
                    reason: !p.canStageCard ? "Nothing due" : "Check split amount"
                    text: p.cards[1]
                    onTapped: componentRoot.app.paying.stageCard(text)
                }
                Btn {
                    objectName: "payInvoiceBtn"
                    width: 128
                    height: 108
                    size: 20
                    text: "Invoice"
                    enabled: p.canStageCard && !p.hasInvoice && p.splitValid
                    reason: p.hasInvoice ? "Already invoiced" : !p.canStageCard ? "Nothing due" : "Check split amount"
                    onTapped: componentRoot.app.paying.payInvoice()
                }
            }

            Keypad { app: componentRoot.app; x: 272 }

            Label {
                objectName: "paySplitGuidance"
                y: 318
                width: 600
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                font.pixelSize: Theme.fontMd
                color: !p.splitValid ? Theme.danger : p.stagedCard ? Theme.textPrimary : Theme.textMuted
                text: !p.splitValid
                    ? "Use backspace to enter " + p.remainingDue + " or less."
                    : p.stagedCard
                        ? "Tap Start " + p.stagedCard + " when you are ready to key " + p.splitAmount + " into the terminal."
                        : "Type a smaller amount to split, or leave blank for the full balance."
            }

            Btn {
                objectName: "payGiftCardBtn"
                visible: p.stagedCard === ""
                y: 372
                width: 600
                height: 64
                size: 20
                text: "Gift card"
                enabled: p.canStageCard
                reason: "Nothing due"
                onTapped: componentRoot.app.paying.payGiftCard()
            }

            Row {
                y: 444
                spacing: 8
                Btn {
                    objectName: "payOthersSecondaryBtn"
                    width: 156
                    height: 64
                    size: 18
                    text: p.stagedCard !== "" ? "Cancel" : "Back to cash"
                    onTapped: p.stagedCard !== "" ? componentRoot.app.paying.cancelCard() : componentRoot.app.payMode("cash")
                }
                Btn {
                    objectName: "payStartCardBtn"
                    visible: p.stagedCard !== ""
                    width: 436
                    height: 64
                    primary: true
                    size: 22
                    enabled: p.canStageCard && p.splitValid
                    reason: !p.canStageCard ? "Nothing due" : "Check split amount"
                    text: "Start " + p.stagedCard + " " + p.splitAmount
                    onTapped: componentRoot.app.paying.startCard()
                }
            }
        }

        Item {
            objectName: "payCardView"
            y: 184
            visible: !p.unsaved && p.mode === "card"
            Label { text: "Key this amount into the card terminal" }
            Label { y: 34; font.pixelSize: Theme.fontHero; font.bold: true; text: p.pending }
            Row {
                y: 150
                spacing: 8
                Btn { width: 194; height: 88; size: 24; primary: true; text: "Approved"; onTapped: componentRoot.app.cardResult("approved") }
                Btn { width: 195; height: 88; size: 24; text: "Not approved"; onTapped: componentRoot.app.cardResult("declined") }
                Btn { width: 195; height: 88; size: 24; text: "Not sure"; onTapped: componentRoot.app.cardResult("unsure") }
            }
        }

        PayMethods { app: componentRoot.app;
            objectName: "payMethodsView"
            y: 184
            visible: !p.unsaved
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

        Label { width: 600; font.pixelSize: Theme.fontH2; font.bold: true; text: reversal.r.title || "" }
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
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    Label { x: 12; y: 10; width: 340; font.bold: true; text: modelData.todo }
                    Label { x: 12; y: 38; width: 340; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: modelData.method }
                    Btn {
                        x: 360
                        y: 8
                        width: 232
                        visible: modelData.card
                        selected: modelData.voided
                        text: modelData.voided ? "\u2713 Voided on the terminal" : "I voided it on the terminal"
                        onTapped: componentRoot.app.toggleVoided(modelData.index)
                    }
                }
            }
        }
        Pager {
            y: 512
            visible: reversal.r.pages > 1
            page: reversal.r.page || 0
            pages: reversal.r.pages || 1
            onTurned: function(delta) { componentRoot.app.turnReversal(delta) }
        }
        Label {
            y: 576
            width: 600
            height: 44
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            color: Theme.danger
            font.bold: true
            text: v.message || (reversal.r.ready ? "" : "Void each card charge on the terminal, then say so beside it.")
        }
        Btn {
            objectName: "payConfirmReversalBtn"
            y: 628
            width: 600
            height: 64
            size: 24
            danger: true
            enabled: !!reversal.r.ready
            reason: "Void cards first"
            text: "Confirm reversal"
            onTapped: componentRoot.app.confirmReverse()
        }
    }

    PaymentSummary { app: componentRoot.app; x: 616; y: 64 }

    Btn {
        objectName: "payRetryButton"
        x: 8
        y: 672
        width: 600
        height: 88
        visible: p.unsaved
        primary: true
        size: 24
        text: "Paid but not saved. Give " + p.change + " change. Try saving again"
        onTapped: componentRoot.app.saveAgain()
    }
}
