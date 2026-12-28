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
        radius: Theme.radiusMd
        color: Theme.surface
        border.color: Theme.borderSubtle

        Column {
            id: cardBody
            x: 16
            y: 16
            width: 368
            spacing: 12

            Label {
                font.pixelSize: Theme.fontLg
                font.bold: true
                text: "Payment summary"
            }

            Item {
                width: 368
                height: 44
                Label {
                    y: 0
                    width: Math.max(0, 360 - origTotalAmount.width)
                    font.pixelSize: Theme.fontBody
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 13
                    font.bold: true
                    text: "Original total"
                }
                Label {
                    y: 24
                    width: Math.max(0, 360 - origTotalAmount.width)
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    text: p.itemCountText
                }
                Label {
                    id: origTotalAmount
                    anchors.right: parent.right
                    y: 0
                    width: Math.min(implicitWidth, 180)
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: Theme.fontHeading
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 16
                    font.bold: true
                    text: p.total
                }
            }

            Rectangle { width: 368; height: 1; color: Theme.divider }

            Column {
                width: 368
                spacing: 8
                Label {
                    font.pixelSize: Theme.fontXs
                    font.bold: true
                    color: Theme.textMuted
                    text: "RECORDED PAYMENTS"
                }
                Label {
                    visible: p.payments.length === 0 && !p.hasPending
                    font.pixelSize: Theme.fontMd
                    color: Theme.textSubtle
                    text: "No payments taken yet"
                }
                Label {
                    visible: p.earlier > 0
                    width: 368
                    font.pixelSize: Theme.fontMd
                    color: Theme.textMuted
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
                Item {
                    visible: p.hasPending
                    width: 368
                    height: 24
                    Label { width: Math.max(0, 360 - pendingAmount.width); color: Theme.danger; text: p.pendingMethod + " (pending)" }
                    Label { id: pendingAmount; anchors.right: parent.right; width: Math.min(implicitWidth, 160); horizontalAlignment: Text.AlignRight; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 13; font.bold: true; color: Theme.danger; text: p.pending }
                }
            }

            Rectangle { width: 368; height: 1; color: Theme.divider }

            Item {
                width: 368
                height: p.cashRounded ? 56 : 34
                Label {
                    y: 4
                    width: Math.max(0, 360 - remDueAmount.width)
                    font.pixelSize: Theme.fontLg
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 14
                    font.bold: true
                    text: "Remaining due"
                }
                Label {
                    id: remDueAmount
                    anchors.right: parent.right
                    y: 0
                    width: Math.min(implicitWidth, 184)
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: Theme.fontH2
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 16
                    font.bold: true
                    text: p.remainingDue
                }
                Label {
                    visible: p.cashRounded
                    y: 34
                    width: 368
                    font.pixelSize: Theme.fontBodySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 12
                    color: Theme.textMuted
                    text: "Cash due: " + p.cashDue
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
        font.pixelSize: Theme.fontMd
        font.bold: true
        color: Theme.danger
        text: p.lockReason
    }

    // One place for both, so a second tap on Reverse payment lands on the safe choice.
    Btn {
        y: 560
        visible: p.canReverse
        width: 400
        height: 64
        size: 20
        danger: !p.reversing
        text: p.reversing ? "Keep payments" : "Reverse payment"
        onTapped: p.reversing ? componentRoot.app.cancelReverse() : componentRoot.app.startReverse()
    }

    Btn {
        y: 632
        width: 400
        height: 64
        size: 24
        text: "Back to the sale"
        enabled: v.count > 0 && !v.entering && !p.locked && !p.unsaved
        reason: p.unsaved ? "Save sale first" : p.locked ? "Reverse payments first" : v.entering ? "Finish entry first" : "Basket is empty"
        onTapped: componentRoot.app.go("sell")
    }
}
