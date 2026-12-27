import QtQuick

Item {
    width: 400
    height: 696
    property var c: app.cartView

    Column {
        spacing: 8
        Item {
            width: 400
            height: 416
            Label {
                visible: c.count === 0
                anchors.centerIn: parent
                width: parent.width - 32
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                color: "#5b6670"
                text: "Tap a product to start a sale"
            }
            Column {
                spacing: 8
                Repeater {
                    model: c.cart
                    Rectangle {
                        width: 400
                        height: 98
                        radius: 8
                        color: "white"
                        border.color: "#c3cad1"
                        Label { x: 8; y: 4; width: 376 - lineTotal.width; text: modelData.name; font.bold: true }
                        Label { id: lineTotal; anchors.right: parent.right; anchors.rightMargin: 8; y: 4; text: modelData.total; font.bold: true }
                        Label { x: 8; y: 26; width: 384; font.pixelSize: 15; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10; color: "#4a545e"; text: modelData.detail }
                        Row {
                            x: 8
                            y: 46
                            spacing: 8
                            enabled: !c.frozen
                            Btn { visible: !modelData.weighed && !modelData.custom; width: 56; height: 48; size: 24; text: "\u2212"; onTapped: app.step(modelData.index, -1) }
                            Btn { visible: !modelData.custom; width: modelData.weighed ? 272 : 96; height: 48; size: modelData.weights ? 14 : 18; text: modelData.weights ? modelData.quantity + " net\n" + modelData.weights : modelData.quantity; onTapped: app.typeQuantity(modelData.index) }
                            Btn { visible: !modelData.weighed && !modelData.custom; width: 56; height: 48; size: 24; text: "+"; onTapped: app.step(modelData.index, 1) }
                            Btn { visible: modelData.custom; width: 168; height: 48; text: "Discount item"; onTapped: app.discountCustom(modelData.index) }
                            Item { width: modelData.custom ? 96 : 40; height: 1; visible: !modelData.weighed }
                            Btn { width: 104; height: 48; danger: true; text: "Remove"; onTapped: app.remove(modelData.index) }
                        }
                    }
                }
            }
        }
        Row {
            spacing: 8
            Btn { width: 128; text: "Previous"; enabled: c.cartBefore; onTapped: app.turnCart(-1) }
            Btn { width: 128; text: "Undo"; enabled: c.canUndo; onTapped: app.undo() }
            Btn { width: 128; text: "Next"; enabled: c.cartAfter; onTapped: app.turnCart(1) }
        }
        Column {
            spacing: 8
            Item {
                width: 400
                height: 64
                Label { x: 8; y: c.discountText || c.lines || c.taxText ? 0 : 18; font.pixelSize: 24; text: "Total" }
                Label { x: 8; y: 30; width: 376 - saleTotal.width; wrapMode: Text.WordWrap; maximumLineCount: 2; font.pixelSize: 14; color: "#4a545e"; text: [c.discountText, c.lines, c.taxText].filter(function(part) { return part }).join("  \u00b7  ") }
                Label { id: saleTotal; anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter; width: Math.min(implicitWidth, 252); horizontalAlignment: Text.AlignRight; font.pixelSize: text.length > 9 ? 30 : 36; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 18; font.bold: true; text: c.total }
            }
            Row {
                spacing: 8
                Btn { width: 128; height: 64; text: "Clear"; enabled: c.count > 0 && !c.frozen; onTapped: app.clear() }
                Btn { width: 128; height: 64; text: "Hold"; enabled: c.canHold; onTapped: app.holdCart() }
                Btn { width: 128; height: 64; text: "Discount"; selected: c.discountText !== ""; enabled: app.screen === "sell" && c.count > 0 && !c.frozen && !c.entering; onTapped: app.openDiscount() }
            }
            Btn {
                width: 400
                height: 64
                primary: app.screen !== "pay"
                size: 24
                text: app.screen === "pay" ? "Back to the sale" : "Pay " + c.total
                enabled: c.count > 0 && !c.entering
                onTapped: app.go(app.screen === "pay" ? "sell" : "pay")
            }
        }
    }
}
