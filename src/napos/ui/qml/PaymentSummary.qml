import QtQuick

Item {
    id: componentRoot
    required property var app
    width: 400
    height: 696
    property var v: componentRoot.app.view
    property var p: v.pay

    Rectangle {
        id: summaryCard
        width: 400
        height: cardBody.implicitHeight + 32
        radius: 8
        color: "white"
        border.color: "#c3cad1"

        Column {
            id: cardBody
            x: 16
            y: 16
            width: 368
            spacing: 12

            Label {
                font.pixelSize: 20
                font.bold: true
                text: "Payment summary"
            }

            Item {
                width: 368
                height: 44
                Label {
                    y: 0
                    width: Math.max(0, 360 - origTotalAmount.width)
                    font.pixelSize: 18
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 13
                    font.bold: true
                    text: "Original total"
                }
                Label {
                    y: 24
                    width: Math.max(0, 360 - origTotalAmount.width)
                    font.pixelSize: 15
                    color: "#4a545e"
                    text: p.itemCountText
                }
                Label {
                    id: origTotalAmount
                    anchors.right: parent.right
                    y: 0
                    width: Math.min(implicitWidth, 180)
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: 20
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 16
                    font.bold: true
                    text: p.total
                }
            }

            Rectangle { width: 368; height: 1; color: "#d8dee4" }

            Column {
                width: 368
                spacing: 8
                Label {
                    font.pixelSize: 13
                    font.bold: true
                    color: "#4a545e"
                    text: "RECORDED PAYMENTS"
                }
                Label {
                    visible: p.payments.length === 0 && !p.hasPending
                    font.pixelSize: 16
                    color: "#5b6670"
                    text: "No payments taken yet"
                }
                Label {
                    visible: p.earlier > 0
                    width: 368
                    font.pixelSize: 16
                    color: "#4a545e"
                    text: "and " + p.earlier + " earlier, " + p.earlierTotal
                }
                Repeater {
                    model: p.payments.slice(p.earlier)
                    Item {
                        width: 368
                        height: 24
                        Label { width: Math.max(0, 360 - paymentAmount.width); text: modelData.method }
                        Label { id: paymentAmount; anchors.right: parent.right; width: Math.min(implicitWidth, 160); horizontalAlignment: Text.AlignRight; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 13; font.bold: true; text: "\u2212" + modelData.amount }
                    }
                }
                Rectangle {
                    objectName: "pendingPaymentRow"
                    visible: p.hasPending
                    width: 368
                    height: 36
                    radius: 6
                    color: "#fff8eb"
                    border.color: "#f3d59b"
                    Label {
                        objectName: "pendingPaymentLabel"
                        x: 10
                        anchors.verticalCenter: parent.verticalCenter
                        width: Math.max(0, 340 - pendingAmount.width)
                        color: "#8a4b08"
                        text: p.pendingMethod + " (pending)"
                    }
                    Label {
                        id: pendingAmount
                        objectName: "pendingPaymentAmount"
                        anchors.right: parent.right
                        anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        width: Math.min(implicitWidth, 150)
                        horizontalAlignment: Text.AlignRight
                        fontSizeMode: Text.HorizontalFit
                        minimumPixelSize: 13
                        font.bold: true
                        color: "#8a4b08"
                        text: p.pending
                    }
                }
            }

            Rectangle { width: 368; height: 1; color: "#d8dee4" }

            Item {
                readonly property bool cashPrimary: p.cashRounded && p.mode === "cash" && !p.reversing
                width: 368
                height: p.cashRounded ? 56 : 34
                Label {
                    objectName: "summaryPrimaryDueLabel"
                    y: 4
                    width: Math.max(0, 360 - remDueAmount.width)
                    font.pixelSize: 20
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 14
                    font.bold: true
                    text: parent.cashPrimary ? "Cash due (rounded)" : "Balance due"
                }
                Label {
                    id: remDueAmount
                    objectName: "summaryPrimaryDueAmount"
                    anchors.right: parent.right
                    y: 0
                    width: Math.min(implicitWidth, 184)
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: 28
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 16
                    font.bold: true
                    text: parent.cashPrimary ? p.cashDue : p.remainingDue
                }
                Label {
                    objectName: "summarySecondaryDueLabel"
                    visible: p.cashRounded
                    y: 34
                    width: 368
                    font.pixelSize: 15
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 12
                    color: "#4a545e"
                    text: parent.cashPrimary ? "Balance due: " + p.remainingDue : "Cash due (rounded): " + p.cashDue
                }
            }
        }
    }

    Label {
        y: summaryCard.height + 12
        x: 4
        width: 392
        visible: p.locked
        wrapMode: Text.WordWrap
        font.pixelSize: 16
        font.bold: true
        color: "#a3261b"
        text: p.lockReason
    }

    // One place for both, so a second tap on Reverse payment lands on the safe choice.
    Btn {
        y: 556
        visible: p.canReverse
        width: 400
        height: 64
        size: 20
        danger: !p.reversing
        text: p.reversing ? "Keep payments" : "Reverse payment"
        onTapped: p.reversing ? componentRoot.app.cancelReverse() : componentRoot.app.startReverse()
    }

    Btn {
        objectName: "payBackToSaleBtn"
        y: 628
        width: 400
        height: 64
        size: 24
        text: "Back to the sale"
        enabled: v.count > 0 && !v.entering && !p.locked && !p.unsaved
        reason: p.unsaved ? "Save sale first" : p.locked ? "Reverse payments first" : v.entering ? "Finish entry first" : "Basket is empty"
        onTapped: componentRoot.app.go("sell")
    }
}
