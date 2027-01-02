pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: componentRoot
    required property Controller app
    property var p: componentRoot.app.pay
    property var s: componentRoot.app.status
    Header { app: componentRoot.app; title: "Pay  \u00b7  " + (componentRoot.p.clerk || "") }
    Btn { x: 896; y: 4; width: 120; height: 48; visible: componentRoot.p.canAdmin; text: "Admin"; onTapped: componentRoot.app.go("admin_home") }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !componentRoot.p.reversing

        Label { font.pixelSize: Theme.fontHeading; text: componentRoot.p.headline }
        Label { id: dueFigure; y: 30; width: Math.min(implicitWidth, 340); font.pixelSize: Theme.fontDisplayLg; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 24; font.bold: true; text: componentRoot.p.due }
        Label { x: Math.max(260, dueFigure.width + 16); y: 52; width: Math.max(0, 600 - x); fontSizeMode: Text.HorizontalFit; minimumPixelSize: 12; color: Theme.textMuted; text: componentRoot.p.rounded }
        Label {
            y: 92
            width: 600
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            visible: (componentRoot.p.payments || []).length > 0
            text: "Taken: " + (componentRoot.p.payments || []).map(function(taken) { return taken.method + " " + taken.amount }).join(", ")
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
            text: componentRoot.s.message || (componentRoot.p.mode === "cash" ? componentRoot.p.hint : componentRoot.p.mode === "others" ? componentRoot.p.splitError : "") || ""
        }

        Item {
            objectName: "payCashView"
            y: 184
            width: 600
            height: 512
            visible: !componentRoot.p.unsaved && componentRoot.p.mode === "cash"
            Grid {
                columns: 2
                spacing: 8
                Btn { width: 108; height: 72; text: "Exact"; onTapped: componentRoot.app.quickCash(0) }
                Repeater {
                    model: (componentRoot.p.currency && componentRoot.p.currency.quickCash) || []
                    Btn { required property var modelData; width: 108; height: 72; size: 22; text: modelData.label; onTapped: componentRoot.app.quickCash(modelData.amount) }
                }
            }
            Keypad { app: componentRoot.app; x: 240; allowDecimal: !!(componentRoot.p.currency && componentRoot.p.currency.allowDecimal) }
            Label { y: 336; text: "Received" }
            Label { y: 360; font.pixelSize: Theme.fontDisplaySm; text: componentRoot.p.received }
            Label { objectName: "payCashRightTitle"; x: 240; y: 336; text: componentRoot.p.part ? "Remaining due" : "Change" }
            Label { objectName: "payCashRightValue"; x: 240; y: 360; font.pixelSize: Theme.fontDisplaySm; font.bold: true; text: componentRoot.p.part ? componentRoot.p.partRemaining : componentRoot.p.change }
            Btn { objectName: "payOtherMethodsBtn"; y: 444; width: 224; height: 64; size: 20; text: "Other payment methods"; onTapped: componentRoot.app.payMode("others") }
            Btn { objectName: "payAcceptCashBtn"; x: 240; y: 444; width: 360; height: 64; primary: true; size: 24; text: componentRoot.p.nothingDue ? "Finish: nothing to pay" : componentRoot.p.zeroCashDue ? "Finish: " + ((componentRoot.p.currency && componentRoot.p.currency.zero) || "") + " cash due" : "Accept cash"; enabled: componentRoot.p.canAccept; reason: componentRoot.p.hint ? "Check cash amount" : "Enter cash amount"; onTapped: componentRoot.app.acceptCash() }
        }

        Item {
            objectName: "payOthersView"
            y: 184
            width: 600
            height: 512
            visible: !componentRoot.p.unsaved && componentRoot.p.mode === "others"

            Rectangle {
                objectName: "paySplitBox"
                width: 264
                height: 80
                radius: Theme.radiusMd
                color: componentRoot.p.splitValid ? Theme.surface : Theme.dangerSurface
                border.color: componentRoot.p.splitValid ? Theme.borderSubtle : Theme.danger
                border.width: componentRoot.p.splitValid ? 1 : 2
                Label {
                    x: 12
                    y: 10
                    font.pixelSize: Theme.fontXs
                    font.bold: true
                    color: componentRoot.p.splitValid ? Theme.textMuted : Theme.danger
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
                    color: componentRoot.p.splitValid ? Theme.textPrimary : Theme.danger
                    text: componentRoot.p.splitAmount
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
                    selected: componentRoot.p.stagedCard === text
                    enabled: !!componentRoot.p.canStageCard && componentRoot.p.splitValid
                    reason: !componentRoot.p.canStageCard ? "Nothing due" : "Check split amount"
                    text: (componentRoot.p.cards || ["", ""])[0]
                    onTapped: componentRoot.app.paying.stageCard(text)
                }
                Btn {
                    width: 128
                    height: 108
                    size: 18
                    enabled: !!componentRoot.p.canStageCard && (componentRoot.p.others || []).length > 0
                    text: componentRoot.p.othersText || ""
                    onTapped: componentRoot.app.paying.payOther("")
                }
                Btn {
                    objectName: "payCreditBtn"
                    width: 128
                    height: 108
                    size: 20
                    selected: componentRoot.p.stagedCard === text
                    enabled: !!componentRoot.p.canStageCard && componentRoot.p.splitValid
                    reason: !componentRoot.p.canStageCard ? "Nothing due" : "Check split amount"
                    text: (componentRoot.p.cards || ["", ""])[1]
                    onTapped: componentRoot.app.paying.stageCard(text)
                }
                Btn {
                    objectName: "payInvoiceBtn"
                    width: 128
                    height: 108
                    size: 20
                    text: "Invoice"
                    enabled: !!componentRoot.p.canStageCard && !componentRoot.p.hasInvoice && componentRoot.p.splitValid
                    reason: componentRoot.p.hasInvoice ? "Already invoiced" : !componentRoot.p.canStageCard ? "Nothing due" : "Check split amount"
                    onTapped: componentRoot.app.paying.payInvoice()
                }
            }

            Keypad { app: componentRoot.app; x: 272; allowDecimal: !!(componentRoot.p.currency && componentRoot.p.currency.allowDecimal) }

            Label {
                objectName: "paySplitGuidance"
                y: 318
                width: 600
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                font.pixelSize: Theme.fontMd
                color: !componentRoot.p.splitValid ? Theme.danger : componentRoot.p.stagedCard ? Theme.textPrimary : Theme.textMuted
                text: !componentRoot.p.splitValid
                    ? "Use backspace to enter " + componentRoot.p.remainingDue + " or less."
                    : componentRoot.p.stagedCard
                        ? "Tap Start " + componentRoot.p.stagedCard + " when you are ready to key " + componentRoot.p.splitAmount + " into the terminal."
                        : "Type a smaller amount to split, or leave blank for the full balance."
            }

            Btn {
                objectName: "payGiftCardBtn"
                visible: componentRoot.p.stagedCard === ""
                y: 372
                width: 600
                height: 64
                size: 20
                text: "Gift card"
                enabled: !!componentRoot.p.canStageCard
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
                    text: componentRoot.p.stagedCard !== "" ? "Cancel" : "Back to cash"
                    onTapped: componentRoot.p.stagedCard !== "" ? componentRoot.app.paying.cancelCard() : componentRoot.app.payMode("cash")
                }
                Btn {
                    objectName: "payStartCardBtn"
                    visible: componentRoot.p.stagedCard !== ""
                    width: 436
                    height: 64
                    primary: true
                    size: 22
                    enabled: !!componentRoot.p.canStageCard && componentRoot.p.splitValid
                    reason: !componentRoot.p.canStageCard ? "Nothing due" : "Check split amount"
                    text: "Start " + componentRoot.p.stagedCard + " " + componentRoot.p.splitAmount
                    onTapped: componentRoot.app.paying.startCard()
                }
            }
        }

        Item {
            objectName: "payCardView"
            y: 184
            visible: !componentRoot.p.unsaved && componentRoot.p.mode === "card"
            Label { text: "Key this amount into the card terminal" }
            Label { y: 34; font.pixelSize: Theme.fontHero; font.bold: true; text: componentRoot.p.pending }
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
            visible: !componentRoot.p.unsaved
        }
    }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!componentRoot.p.reversing
        property var r: componentRoot.p.reversal || ({})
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
                    id: delegateItem
                    required property var modelData
                    required property int index
                    width: 600
                    height: 72
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    Label { x: 12; y: 10; width: 340; font.bold: true; text: delegateItem.modelData.todo }
                    Label { x: 12; y: 38; width: 340; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: delegateItem.modelData.method }
                    Btn {
                        x: 360
                        y: 8
                        width: 232
                        visible: delegateItem.modelData.card
                        selected: delegateItem.modelData.voided
                        text: delegateItem.modelData.voided ? "\u2713 Voided on the terminal" : "I voided it on the terminal"
                        onTapped: componentRoot.app.toggleVoided(delegateItem.modelData.index)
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
            text: componentRoot.s.message || (reversal.r.ready ? "" : "Void each card charge on the terminal, then say so beside it.")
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
        visible: componentRoot.p.unsaved
        primary: true
        size: 24
        text: "Paid but not saved. Give " + componentRoot.p.change + " change. Try saving again"
        onTapped: componentRoot.app.saveAgain()
    }
}
