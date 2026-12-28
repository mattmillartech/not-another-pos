import QtQuick

Item {
    id: componentRoot
    required property var app
    width: 400
    height: 696
    property var v: componentRoot.app.view

    Column {
        spacing: 8
        Item {
            width: 400
            height: 416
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
                spacing: 8
                Repeater {
                    model: v.cart
                    Rectangle {
                        width: 400
                        height: 98
                        radius: Theme.radiusMd
                        color: Theme.surface
                        border.color: Theme.borderSubtle
                        Label { x: 8; y: 4; width: 376 - lineTotal.width; text: modelData.name; font.bold: true }
                        Label { id: lineTotal; anchors.right: parent.right; anchors.rightMargin: 8; y: 4; text: modelData.total; font.bold: true }
                        Label { x: 8; y: 26; width: 384; elide: Text.ElideRight; font.pixelSize: Theme.fontBodySm; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10; color: Theme.textMuted; text: modelData.detail }
                        Row {
                            x: 8
                            y: 46
                            spacing: 8
                            enabled: !v.frozen
                            Btn { visible: !modelData.weighed && !modelData.custom; width: 56; height: 48; size: 24; text: "\u2212"; onTapped: componentRoot.app.step(modelData.index, -1) }
                            Btn { visible: !modelData.custom; width: modelData.weighed ? 216 : 88; height: 48; size: modelData.weights ? 15 : 18; text: modelData.weights ? modelData.quantity + " net" : modelData.quantity; note: modelData.weights; onTapped: componentRoot.app.typeQuantity(modelData.index) }
                            Btn { visible: !modelData.weighed && !modelData.custom; width: 56; height: 48; size: 24; text: "+"; onTapped: componentRoot.app.step(modelData.index, 1) }
                            Btn { visible: modelData.custom; width: 216; height: 48; text: "Discount item"; onTapped: componentRoot.app.discountCustom(modelData.index) }
                            Btn { width: 68; height: 48; selected: !!modelData.note; text: "Note"; onTapped: componentRoot.app.editLineNote(modelData.index) }
                            Btn { width: 84; height: 48; danger: true; text: "Remove"; onTapped: componentRoot.app.remove(modelData.index) }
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
                height: 92
                property bool hasNote: !!v.saleNote
                Label {
                    x: 8
                    y: v.taxText ? 0 : (parent.hasNote ? 10 : 16)
                    width: 260
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    text: v.discountText ? "Subtotal  \u00b7  " + v.discountText : "Subtotal"
                }
                Label {
                    anchors.right: parent.right
                    anchors.rightMargin: 8
                    y: v.taxText ? 0 : (parent.hasNote ? 10 : 16)
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textPrimary
                    text: v.subtotal
                }
                Label {
                    visible: v.taxText !== ""
                    x: 8
                    y: parent.hasNote ? 18 : 20
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    text: "Tax"
                }
                Label {
                    visible: v.taxText !== ""
                    x: 48
                    y: parent.hasNote ? 18 : 20
                    width: 344
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: Theme.fontBodySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 11
                    color: Theme.textMuted
                    text: v.taxText
                }
                Rectangle {
                    x: 8
                    y: parent.hasNote ? 36 : 41
                    width: 384
                    height: 1
                    color: Theme.borderSubtle
                }
                Label {
                    x: 8
                    y: parent.hasNote ? (v.lines ? 38 : 44) : (v.lines ? 44 : 52)
                    font.pixelSize: Theme.fontTitle
                    text: "Total"
                }
                Label {
                    visible: v.lines !== ""
                    x: 8
                    y: parent.hasNote ? 59 : 70
                    width: 376 - saleTotal.width
                    font.pixelSize: Theme.fontXs
                    color: Theme.textMuted
                    text: v.lines
                }
                Label {
                    id: saleTotal
                    anchors.right: parent.right
                    anchors.rightMargin: 8
                    y: parent.hasNote ? 38 : 44
                    height: parent.hasNote ? 34 : 44
                    verticalAlignment: Text.AlignVCenter
                    width: Math.min(implicitWidth, 252)
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: text.length > 9 ? Theme.fontH2 : Theme.fontDisplaySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 18
                    font.bold: true
                    text: v.total
                }
                Label {
                    objectName: "cartSaleNote"
                    visible: parent.hasNote
                    x: 8
                    y: 74
                    width: 384
                    height: 18
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    text: v.saleNote ? "Note: " + v.saleNote : ""
                }
            }
            Row {
                spacing: 8
                Btn {
                    width: 94
                    height: 48
                    danger: true
                    selected: v.confirmClear
                    size: v.confirmClear ? 14 : 18
                    text: v.confirmClear ? "Tap again to clear" : "Clear"
                    enabled: v.count > 0 && !v.frozen
                    reason: v.frozen ? "Payment taken" : "Basket is empty"
                    onTapped: componentRoot.app.clear()
                }
                Btn { width: 94; height: 48; text: "Hold"; enabled: v.canHold; reason: v.entering ? "Finish entry first" : v.frozen ? "Payment taken" : "Basket is empty"; onTapped: componentRoot.app.holdCart() }
                Btn { width: 94; height: 48; text: "Discount"; selected: v.discountText !== ""; enabled: v.screen === "sell" && v.count > 0 && !v.frozen && !v.entering; reason: v.entering ? "Finish entry first" : v.frozen ? "Payment taken" : v.count === 0 ? "Basket is empty" : "Return to Sell"; onTapped: componentRoot.app.openDiscount() }
                Btn { width: 94; height: 48; text: "Note"; selected: !!v.saleNote; enabled: v.count > 0 && !v.frozen && !v.entering; reason: v.entering ? "Finish entry first" : v.frozen ? "Payment taken" : "Basket is empty"; onTapped: componentRoot.app.editSaleNote() }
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
