pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: cart
    required property var app
    width: 400
    height: 696
    property var v: cart.app.view

    Column {
        spacing: 8
        Item {
            width: 400
            height: 416
            Label {
                visible: cart.v.count === 0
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
                    model: cart.v.cart
                    Rectangle {
                        id: line
                        required property var modelData
                        width: 400
                        height: 98
                        radius: 8
                        color: "white"
                        border.color: "#c3cad1"
                        Label { x: 8; y: 4; width: 376 - lineTotal.width; text: line.modelData.name; font.bold: true }
                        Label { id: lineTotal; anchors.right: parent.right; anchors.rightMargin: 8; y: 4; text: line.modelData.total; font.bold: true }
                        Label { x: 8; y: 26; width: 384; font.pixelSize: 15; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10; color: "#4a545e"; text: line.modelData.detail }
                        Row {
                            x: 8
                            y: 46
                            spacing: 8
                            enabled: !cart.v.frozen
                            Btn { visible: !line.modelData.weighed && !line.modelData.custom; width: 56; height: 48; size: 24; text: "\u2212"; onTapped: cart.app.step(line.modelData.index, -1) }
                            Btn { visible: !line.modelData.custom; width: line.modelData.weighed ? 272 : 96; height: 48; size: line.modelData.weights ? 14 : 18; text: line.modelData.weights ? line.modelData.quantity + " net\n" + line.modelData.weights : line.modelData.quantity; onTapped: cart.app.typeQuantity(line.modelData.index) }
                            Btn { visible: !line.modelData.weighed && !line.modelData.custom; width: 56; height: 48; size: 24; text: "+"; onTapped: cart.app.step(line.modelData.index, 1) }
                            Btn { visible: line.modelData.custom; width: 168; height: 48; text: "Discount item"; onTapped: cart.app.discountCustom(line.modelData.index) }
                            Item { width: line.modelData.custom ? 96 : 40; height: 1; visible: !line.modelData.weighed }
                            Btn { width: 104; height: 48; danger: true; text: "Remove"; onTapped: cart.app.remove(line.modelData.index) }
                        }
                    }
                }
            }
        }
        Row {
            spacing: 8
            Btn { width: 128; text: "Previous"; enabled: cart.v.cartBefore; onTapped: cart.app.turnCart(-1) }
            Btn { width: 128; text: "Undo"; enabled: cart.v.canUndo; onTapped: cart.app.undo() }
            Btn { width: 128; text: "Next"; enabled: cart.v.cartAfter; onTapped: cart.app.turnCart(1) }
        }
        Column {
            spacing: 8
            Item {
                width: 400
                height: 64
                Label { x: 8; y: cart.v.discountText || cart.v.lines || cart.v.taxText ? 0 : 18; font.pixelSize: 24; text: "Total" }
                Label { x: 8; y: 30; width: 376 - saleTotal.width; wrapMode: Text.WordWrap; maximumLineCount: 2; font.pixelSize: 14; color: "#4a545e"; text: [cart.v.discountText, cart.v.lines, cart.v.taxText].filter(function(part) { return part }).join("  \u00b7  ") }
                Label { id: saleTotal; anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter; width: Math.min(implicitWidth, 252); horizontalAlignment: Text.AlignRight; font.pixelSize: text.length > 9 ? 30 : 36; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 18; font.bold: true; text: cart.v.total }
            }
            Row {
                spacing: 8
                Btn { width: 128; height: 64; text: "Clear"; enabled: cart.v.count > 0 && !cart.v.frozen; onTapped: cart.app.clear() }
                Btn { width: 128; height: 64; text: "Hold"; enabled: cart.v.canHold; onTapped: cart.app.holdCart() }
                Btn { width: 128; height: 64; text: "Discount"; selected: cart.v.discountText !== ""; enabled: cart.v.screen === "sell" && cart.v.count > 0 && !cart.v.frozen && !cart.v.entering; onTapped: cart.app.openDiscount() }
            }
            Btn {
                width: 400
                height: 64
                primary: cart.v.screen !== "pay"
                size: 24
                text: cart.v.screen === "pay" ? "Back to the sale" : "Pay " + cart.v.total
                enabled: cart.v.count > 0 && !cart.v.entering
                onTapped: cart.app.go(cart.v.screen === "pay" ? "sell" : "pay")
            }
        }
    }
}
