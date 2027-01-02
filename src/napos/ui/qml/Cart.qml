pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: componentRoot
    required property Controller app
    width: 400
    height: 696
    property var v: componentRoot.app.cart

    Column {
        spacing: 6
        Item {
            width: 400
            height: 378
            Label {
                visible: componentRoot.v.count === 0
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
                    model: componentRoot.app.cartModel
                    Rectangle {
                        id: delegateItem
                        required property int lineIndex
                        required property string name
                        required property string total
                        required property string detail
                        required property string note
                        required property string quantity
                        required property string weights
                        required property bool weighed
                        required property string packName
                        required property bool canDropPack
                        required property bool canStepDown
                        required property bool editing
                        required property bool custom
                        required property bool giftCard
                        width: 400
                        height: 90
                        radius: Theme.radiusMd
                        color: Theme.surface
                        border.color: Theme.borderSubtle
                        Label { x: 8; y: 2; width: 376 - lineTotal.width; text: delegateItem.name; font.bold: true }
                        Label { id: lineTotal; anchors.right: parent.right; anchors.rightMargin: 8; y: 2; text: delegateItem.total; font.bold: true }
                        Label { x: 8; y: 22; width: 384; elide: Text.ElideRight; font.pixelSize: Theme.fontBodySm; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10; color: Theme.textMuted; text: delegateItem.detail }
                        Row {
                            id: lineButtons
                            readonly property bool packed: !!delegateItem.packName
                            x: 8
                            y: 40
                            spacing: packed ? 2 : 8
                            enabled: !componentRoot.v.frozen
                            Btn { objectName: "dropPackBtn"; visible: lineButtons.packed; width: 64; height: 48; size: 14; text: "\u2212 " + delegateItem.packName; enabled: delegateItem.canDropPack; onTapped: componentRoot.app.stepPack(delegateItem.lineIndex, -1) }
                            Btn { objectName: "stepDownBtn"; visible: !delegateItem.weighed && !delegateItem.custom && !delegateItem.giftCard; width: lineButtons.packed ? 38 : 56; height: 48; size: 24; text: "\u2212"; enabled: !!delegateItem.canStepDown; onTapped: componentRoot.app.step(delegateItem.lineIndex, -1) }
                            Btn { visible: !delegateItem.custom && !delegateItem.giftCard; width: delegateItem.weighed ? 216 : lineButtons.packed ? 52 : 88; height: 48; size: delegateItem.weights ? 15 : lineButtons.packed ? 16 : 18; minimumLabelSize: lineButtons.packed ? 12 : Theme.fontSm; text: delegateItem.weights ? delegateItem.quantity + " net" : delegateItem.quantity; note: delegateItem.weights; onTapped: componentRoot.app.typeQuantity(delegateItem.lineIndex) }
                            Btn { visible: !delegateItem.weighed && !delegateItem.custom && !delegateItem.giftCard; width: lineButtons.packed ? 38 : 56; height: 48; size: 24; text: "+"; onTapped: componentRoot.app.step(delegateItem.lineIndex, 1) }
                            Btn { objectName: "addPackBtn"; visible: lineButtons.packed; width: 64; height: 48; size: 14; text: "+ " + delegateItem.packName; onTapped: componentRoot.app.stepPack(delegateItem.lineIndex, 1) }
                            Btn { objectName: "editLineBtn"; visible: !delegateItem.custom && !delegateItem.giftCard; width: lineButtons.packed ? 48 : 68; height: 48; size: lineButtons.packed ? 15 : 18; selected: !!delegateItem.editing; text: "Edit"; onTapped: componentRoot.app.typeQuantity(delegateItem.lineIndex) }
                            Btn { visible: delegateItem.custom; width: 168; height: 48; text: "Discount item"; onTapped: componentRoot.app.discountCustom(delegateItem.lineIndex) }
                            Item { width: delegateItem.custom ? 28 : 0; height: 1; visible: delegateItem.custom }
                            Btn { visible: delegateItem.custom || delegateItem.giftCard; width: 68; height: 48; selected: !!delegateItem.note; text: "Note"; onTapped: componentRoot.app.editLineNote(delegateItem.lineIndex) }
                            Btn { width: lineButtons.packed ? 68 : 84; height: 48; size: lineButtons.packed ? 15 : 18; text: "Remove"; onTapped: componentRoot.app.remove(delegateItem.lineIndex) }
                        }
                    }
                }
            }
        }
        Row {
            spacing: 8
            Btn { width: 128; height: 48; text: "Previous"; enabled: componentRoot.v.cartBefore; onTapped: componentRoot.app.turnCart(-1) }
            Btn { width: 128; height: 48; text: "Undo"; enabled: componentRoot.v.canUndo; onTapped: componentRoot.app.undo() }
            Btn { width: 128; height: 48; text: "Next"; enabled: componentRoot.v.cartAfter; onTapped: componentRoot.app.turnCart(1) }
        }
        Column {
            spacing: 6
            Item {
                width: 400
                height: 80
                Label {
                    x: 8
                    y: componentRoot.v.taxText ? 0 : 12
                    width: 384 - subtotalLabel.width - 8
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontBodySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 11
                    color: Theme.textMuted
                    text: componentRoot.v.discountText ? "Subtotal  \u00b7  " + componentRoot.v.discountText : "Subtotal"
                }
                Label {
                    id: subtotalLabel
                    anchors.right: parent.right
                    anchors.rightMargin: 8
                    y: componentRoot.v.taxText ? 0 : 12
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textPrimary
                    text: componentRoot.v.subtotal
                }
                Label {
                    visible: componentRoot.v.taxText !== ""
                    x: 8
                    y: 18
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    text: "Tax"
                }
                Label {
                    visible: componentRoot.v.taxText !== ""
                    x: 48
                    y: 18
                    width: 344
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: Theme.fontBodySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 11
                    font.bold: !!componentRoot.v.taxExempt
                    color: componentRoot.v.taxExempt ? Theme.selected : Theme.textMuted
                    text: componentRoot.v.taxText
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
                    y: componentRoot.v.lines ? 38 : 46
                    font.pixelSize: Theme.fontTitle
                    text: "Total"
                }
                Label {
                    visible: componentRoot.v.lines !== ""
                    x: 8
                    y: 62
                    width: 376 - saleTotal.width
                    font.pixelSize: Theme.fontXs
                    color: Theme.textMuted
                    text: componentRoot.v.lines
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
                    text: componentRoot.v.total
                }
            }
            Row {
                spacing: 8
                Btn {
                    width: 128
                    height: 48
                    danger: true
                    selected: componentRoot.v.confirmClear
                    size: componentRoot.v.confirmClear ? 15 : 18
                    text: componentRoot.v.confirmClear ? "Tap again to clear" : "Clear"
                    enabled: componentRoot.v.count > 0 && !componentRoot.v.frozen
                    reason: componentRoot.v.frozen ? "Payment taken" : "Basket is empty"
                    onTapped: componentRoot.app.clear()
                }
                Btn { width: 128; height: 48; text: "Hold"; enabled: componentRoot.v.canHold; reason: componentRoot.v.entering ? "Finish entry first" : componentRoot.v.frozen ? "Payment taken" : "Basket is empty"; onTapped: componentRoot.app.holdCart() }
                Btn { width: 128; height: 48; text: "Discount"; selected: componentRoot.v.discountText !== ""; enabled: componentRoot.v.screen === "sell" && componentRoot.v.count > 0 && !componentRoot.v.frozen && !componentRoot.v.entering; reason: componentRoot.v.entering ? "Finish entry first" : componentRoot.v.frozen ? "Payment taken" : componentRoot.v.count === 0 ? "Basket is empty" : "Return to Sell"; onTapped: componentRoot.app.openDiscount() }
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
                    note: componentRoot.v.saleNote
                    selected: !!componentRoot.v.saleNote
                    enabled: componentRoot.v.count > 0 && !componentRoot.v.frozen && !componentRoot.v.entering
                    reason: componentRoot.v.entering ? "Finish entry first" : componentRoot.v.frozen ? "Payment taken" : "Basket is empty"
                    onTapped: componentRoot.app.editSaleNote()
                }
                Btn {
                    objectName: "sellGiftCardBtn"
                    width: extraActions.buttonWidth
                    height: 48
                    text: "Gift card"
                    enabled: componentRoot.v.screen === "sell" && !componentRoot.v.frozen && !componentRoot.v.entering
                    reason: componentRoot.v.entering ? "Finish entry first" : componentRoot.v.frozen ? "Payment taken" : "Return to Sell"
                    onTapped: componentRoot.app.giftCards.openGiftCardSell()
                }
                Btn { width: extraActions.buttonWidth; height: 48; text: "Tax"; selected: !!componentRoot.v.taxExemptOpen || !!componentRoot.v.taxExempt; enabled: componentRoot.v.screen === "sell" && componentRoot.v.count > 0 && !componentRoot.v.frozen && !componentRoot.v.entering && (!!componentRoot.v.taxSettings.enabled || !!componentRoot.v.taxExempt); reason: componentRoot.v.entering ? "Finish entry first" : componentRoot.v.frozen ? "Payment taken" : componentRoot.v.count === 0 ? "Basket is empty" : componentRoot.v.screen !== "sell" ? "Return to Sell" : "Tax is off"; onTapped: componentRoot.app.openTaxExempt() }
            }
            Btn {
                width: 400
                height: 64
                primary: componentRoot.v.screen !== "pay"
                size: 24
                text: componentRoot.v.screen === "pay" ? "Back to the sale" : "Pay " + componentRoot.v.total
                enabled: componentRoot.v.count > 0 && !componentRoot.v.entering
                reason: componentRoot.v.entering ? "Finish entry first" : "Basket is empty"
                onTapped: componentRoot.app.go(componentRoot.v.screen === "pay" ? "sell" : "pay")
            }
        }
    }
}
