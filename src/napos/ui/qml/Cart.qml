import QtQuick

Item {
    id: componentRoot
    required property var app
    width: 400
    height: 696
    property var v: componentRoot.app.cart

    Column {
        spacing: 6
        Item {
            width: 400
            height: 378
            Label {
                visible: v.count === 0
                anchors.centerIn: parent
                width: parent.width - 32
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                color: Theme.textSubtle
                text: "Tap a product to start a sale"
            }
            Column {
                spacing: 6
                Repeater {
                    model: v.cart
                    Rectangle {
                        width: 400
                        height: 90
                        radius: Theme.radiusMd
                        color: Theme.surface
                        border.color: Theme.borderSubtle
                        Label { x: 8; y: 2; width: 376 - lineTotal.width; text: modelData.name; font.bold: true }
                        Label { id: lineTotal; anchors.right: parent.right; anchors.rightMargin: 8; y: 2; text: modelData.total; font.bold: true }
                        Label { x: 8; y: 22; width: 384; elide: Text.ElideRight; font.pixelSize: Theme.fontBodySm; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10; color: Theme.textMuted; text: modelData.detail }
                        Row {
                            id: lineButtons
                            readonly property bool packed: !!modelData.packName
                            x: 8
                            y: 40
                            spacing: packed ? 4 : 8
                            enabled: !v.frozen
                            Btn { objectName: "dropPackBtn"; visible: lineButtons.packed; width: 64; height: 48; size: 14; text: "\u2212 " + modelData.packName; enabled: modelData.canDropPack; onTapped: componentRoot.app.stepPack(modelData.index, -1) }
                            Btn { objectName: "stepDownBtn"; visible: !modelData.weighed && !modelData.custom && !modelData.giftCard; width: lineButtons.packed ? 38 : 56; height: 48; size: 24; text: "\u2212"; enabled: !!modelData.canStepDown; onTapped: componentRoot.app.step(modelData.index, -1) }
                            Btn { visible: !modelData.custom && !modelData.giftCard; width: modelData.weighed ? 216 : lineButtons.packed ? 40 : 88; height: 48; size: modelData.weights ? 15 : lineButtons.packed ? 16 : 18; text: modelData.weights ? modelData.quantity + " net" : modelData.quantity; note: modelData.weights; onTapped: componentRoot.app.typeQuantity(modelData.index) }
                            Btn { visible: !modelData.weighed && !modelData.custom && !modelData.giftCard; width: lineButtons.packed ? 38 : 56; height: 48; size: 24; text: "+"; onTapped: componentRoot.app.step(modelData.index, 1) }
                            Btn { objectName: "addPackBtn"; visible: lineButtons.packed; width: 64; height: 48; size: 14; text: "+ " + modelData.packName; onTapped: componentRoot.app.stepPack(modelData.index, 1) }
                            Btn { objectName: "editLineBtn"; visible: !modelData.custom && !modelData.giftCard; width: lineButtons.packed ? 48 : 68; height: 48; size: lineButtons.packed ? 15 : 18; selected: !!modelData.editing; text: "Edit"; onTapped: componentRoot.app.typeQuantity(modelData.index) }
                            Btn { visible: modelData.custom; width: 168; height: 48; text: "Discount item"; onTapped: componentRoot.app.discountCustom(modelData.index) }
                            Item { width: modelData.custom ? 28 : 0; height: 1; visible: modelData.custom }
                            Btn { visible: modelData.custom || modelData.giftCard; width: 68; height: 48; selected: !!modelData.note; text: "Note"; onTapped: componentRoot.app.editLineNote(modelData.index) }
                            Btn { width: lineButtons.packed ? 68 : 84; height: 48; size: lineButtons.packed ? 15 : 18; text: "Remove"; onTapped: componentRoot.app.remove(modelData.index) }
                        }
                    }
                }
            }
        }
        Row {
            spacing: 8
            Btn { width: 128; height: 48; text: "Previous"; enabled: v.cartBefore; onTapped: componentRoot.app.turnCart(-1) }
            Btn { width: 128; height: 48; text: "Undo"; enabled: v.canUndo; onTapped: componentRoot.app.undo() }
            Btn { width: 128; height: 48; text: "Next"; enabled: v.cartAfter; onTapped: componentRoot.app.turnCart(1) }
        }
        Column {
            spacing: 6
            Item {
                width: 400
                height: 80
                Label {
                    x: 8
                    y: v.taxText ? 0 : 12
                    width: 260
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    text: v.discountText ? "Subtotal  \u00b7  " + v.discountText : "Subtotal"
                }
                Label {
                    anchors.right: parent.right
                    anchors.rightMargin: 8
                    y: v.taxText ? 0 : 12
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textPrimary
                    text: v.subtotal
                }
                Label {
                    visible: v.taxText !== ""
                    x: 8
                    y: 18
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    text: "Tax"
                }
                Label {
                    visible: v.taxText !== ""
                    x: 48
                    y: 18
                    width: 344
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: Theme.fontBodySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 11
                    font.bold: !!v.taxExempt
                    color: v.taxExempt ? Theme.selected : Theme.textMuted
                    text: v.taxText
                }
                Rectangle {
                    x: 8
                    y: 36
                    width: 384
                    height: 1
                    color: Theme.borderSubtle
                }
                Label {
                    x: 8
                    y: v.lines ? 38 : 46
                    font.pixelSize: Theme.fontTitle
                    text: "Total"
                }
                Label {
                    visible: v.lines !== ""
                    x: 8
                    y: 62
                    width: 376 - saleTotal.width
                    font.pixelSize: Theme.fontXs
                    color: Theme.textMuted
                    text: v.lines
                }
                Label {
                    id: saleTotal
                    anchors.right: parent.right
                    anchors.rightMargin: 8
                    y: 38
                    height: 40
                    verticalAlignment: Text.AlignVCenter
                    width: Math.min(implicitWidth, 252)
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: text.length > 9 ? Theme.fontH2 : Theme.fontDisplaySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 18
                    font.bold: true
                    text: v.total
                }
            }
            Row {
                spacing: 8
                Btn {
                    width: 128
                    height: 48
                    danger: true
                    selected: v.confirmClear
                    size: v.confirmClear ? 15 : 18
                    text: v.confirmClear ? "Tap again to clear" : "Clear"
                    enabled: v.count > 0 && !v.frozen
                    reason: v.frozen ? "Payment taken" : "Basket is empty"
                    onTapped: componentRoot.app.clear()
                }
                Btn { width: 128; height: 48; text: "Hold"; enabled: v.canHold; reason: v.entering ? "Finish entry first" : v.frozen ? "Payment taken" : "Basket is empty"; onTapped: componentRoot.app.holdCart() }
                Btn { width: 128; height: 48; text: "Discount"; selected: v.discountText !== ""; enabled: v.screen === "sell" && v.count > 0 && !v.frozen && !v.entering; reason: v.entering ? "Finish entry first" : v.frozen ? "Payment taken" : v.count === 0 ? "Basket is empty" : "Return to Sell"; onTapped: componentRoot.app.openDiscount() }
            }
            Row {
                id: extraActions
                width: 400
                spacing: 8
                readonly property int buttonWidth: (width - spacing * (children.length - 1)) / children.length
                Btn {
                    objectName: "cartSaleNote"
                    width: extraActions.buttonWidth
                    height: 48
                    text: "Sale note"
                    note: v.saleNote
                    selected: !!v.saleNote
                    enabled: v.count > 0 && !v.frozen && !v.entering
                    reason: v.entering ? "Finish entry first" : v.frozen ? "Payment taken" : "Basket is empty"
                    onTapped: componentRoot.app.editSaleNote()
                }
                Btn {
                    objectName: "sellGiftCardBtn"
                    width: extraActions.buttonWidth
                    height: 48
                    text: "Gift card"
                    enabled: v.screen === "sell" && !v.frozen && !v.entering
                    reason: v.entering ? "Finish entry first" : v.frozen ? "Payment taken" : "Return to Sell"
                    onTapped: componentRoot.app.openGiftCardSell()
                }
                Btn { width: extraActions.buttonWidth; height: 48; text: "Tax"; selected: !!v.taxExemptOpen || !!v.taxExempt; enabled: v.screen === "sell" && v.count > 0 && !v.frozen && !v.entering && (!!v.taxSettings.enabled || !!v.taxExempt); reason: v.entering ? "Finish entry first" : v.frozen ? "Payment taken" : v.count === 0 ? "Basket is empty" : v.screen !== "sell" ? "Return to Sell" : "Tax is off"; onTapped: componentRoot.app.openTaxExempt() }
            }
            Btn {
                width: 400
                height: 64
                primary: v.screen !== "pay"
                size: 24
                text: v.screen === "pay" ? "Back to the sale" : "Pay " + v.total
                enabled: v.count > 0 && !v.entering
                reason: v.entering ? "Finish entry first" : "Basket is empty"
                onTapped: componentRoot.app.go(v.screen === "pay" ? "sell" : "pay")
            }
        }
    }
}
