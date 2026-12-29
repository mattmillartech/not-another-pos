pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: componentRoot
    required property Controller app
    width: 400
    height: 696
    property var p: componentRoot.app.pay
    property var c: componentRoot.app.cart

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

            Label {
                objectName: "summaryCustomerLabel"
                visible: !!(componentRoot.p.customerName)
                width: 368
                font.pixelSize: Theme.fontMd
                font.bold: true
                color: Theme.selected
                elide: Text.ElideRight
                text: "Customer: " + (componentRoot.p.customerName || "")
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
                    text: componentRoot.p.itemCountText
                }
                Label {
                    id: origTotalAmount
                    anchors.right: parent.right
                    y: 0
                    width: Math.min(implicitWidth, 180)
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: Theme.fontLg
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 16
                    font.bold: true
                    text: componentRoot.p.total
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
                    visible: (componentRoot.p.payments || []).length === 0 && !componentRoot.p.hasPending
                    font.pixelSize: Theme.fontMd
                    color: Theme.textSubtle
                    text: "No payments taken yet"
                }
                Label {
                    visible: (componentRoot.p.earlier || 0) > 0
                    width: 368
                    font.pixelSize: Theme.fontMd
                    color: Theme.textMuted
                    text: "and " + componentRoot.p.earlier + " earlier, " + componentRoot.p.earlierTotal
                }
                Repeater {
                    model: (componentRoot.p.payments || []).slice(componentRoot.p.earlier || 0)
                    Item {
                        id: delegateItem
                        required property var modelData
                        width: 368
                        height: 24
                        Label { width: Math.max(0, 360 - paymentAmount.width); text: delegateItem.modelData.method }
                        Label { id: paymentAmount; anchors.right: parent.right; width: Math.min(implicitWidth, 160); horizontalAlignment: Text.AlignRight; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 13; font.bold: true; text: "\u2212" + delegateItem.modelData.amount }
                    }
                }
                Rectangle {
                    objectName: "pendingPaymentRow"
                    visible: componentRoot.p.hasPending
                    width: 368
                    height: 36
                    radius: Theme.radiusMd
                    color: Theme.warningSurface
                    border.color: Theme.warningBorder
                    Label {
                        objectName: "pendingPaymentLabel"
                        x: 10
                        anchors.verticalCenter: parent.verticalCenter
                        width: Math.max(0, 340 - pendingAmount.width)
                        color: Theme.warningText
                        text: componentRoot.p.pendingMethod + " (pending)"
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
                        color: Theme.warningText
                        text: componentRoot.p.pending
                    }
                }
            }

            Rectangle { width: 368; height: 1; color: Theme.divider }

            Item {
                readonly property bool cashPrimary: componentRoot.p.cashRounded && componentRoot.p.mode === "cash" && !componentRoot.p.reversing
                width: 368
                height: componentRoot.p.cashRounded ? 56 : 34
                Label {
                    objectName: "summaryPrimaryDueLabel"
                    y: 4
                    width: Math.max(0, 360 - remDueAmount.width)
                    font.pixelSize: Theme.fontLg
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
                    font.pixelSize: Theme.fontH2
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 16
                    font.bold: true
                    text: parent.cashPrimary ? componentRoot.p.cashDue : componentRoot.p.remainingDue
                }
                Label {
                    objectName: "summarySecondaryDueLabel"
                    visible: componentRoot.p.cashRounded
                    y: 34
                    width: 368
                    font.pixelSize: Theme.fontBodySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 12
                    color: Theme.textMuted
                    text: parent.cashPrimary ? "Balance due: " + componentRoot.p.remainingDue : "Cash due (rounded): " + componentRoot.p.cashDue
                }
            }
        }
    }

    Label {
        y: summaryCard.height + 12
        x: 4
        width: 392
        visible: componentRoot.p.locked
        wrapMode: Text.WordWrap
        font.pixelSize: Theme.fontMd
        font.bold: true
        color: Theme.danger
        text: componentRoot.p.lockReason
    }

    // One place for both, so a second tap on Reverse payment lands on the safe choice.
    Btn {
        y: 556
        visible: componentRoot.p.canReverse
        width: 400
        height: 64
        size: 20
        danger: !componentRoot.p.reversing
        text: componentRoot.p.reversing ? "Keep payments" : "Reverse payment"
        onTapped: componentRoot.p.reversing ? componentRoot.app.cancelReverse() : componentRoot.app.startReverse()
    }

    Btn {
        objectName: "payBackToSaleBtn"
        y: 628
        width: 400
        height: 64
        size: 24
        text: "Back to the sale"
        enabled: componentRoot.c.count > 0 && !componentRoot.c.entering && !componentRoot.p.locked && !componentRoot.p.unsaved
        reason: componentRoot.p.unsaved ? "Save sale first" : componentRoot.p.locked ? "Reverse payments first" : componentRoot.c.entering ? "Finish entry first" : "Basket is empty"
        onTapped: componentRoot.app.go("sell")
    }
}
