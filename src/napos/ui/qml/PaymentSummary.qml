import QtQuick

Item {
    id: summary
    required property var app
    width: 400
    height: 696
    property var v: summary.app.view
    property var p: summary.v.pay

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
                    font.pixelSize: 18
                    font.bold: true
                    text: "Original total"
                }
                Label {
                    y: 24
                    font.pixelSize: 15
                    color: "#4a545e"
                    text: summary.p.itemCountText
                }
                Label {
                    anchors.right: parent.right
                    y: 0
                    font.pixelSize: 24
                    font.bold: true
                    text: summary.p.total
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
                    visible: summary.p.payments.length === 0 && !summary.p.hasPending
                    font.pixelSize: 16
                    color: "#5b6670"
                    text: "No payments taken yet"
                }
                Label {
                    visible: summary.p.earlier > 0
                    width: 368
                    font.pixelSize: 16
                    color: "#4a545e"
                    text: "and " + summary.p.earlier + " earlier, " + summary.p.earlierTotal
                }
                Repeater {
                    model: summary.p.payments.slice(summary.p.earlier)
                    Item {
                        id: paymentRow
                        required property var modelData
                        width: 368
                        height: 24
                        Label { width: 240; text: paymentRow.modelData.method }
                        Label { anchors.right: parent.right; font.bold: true; text: "\u2212" + paymentRow.modelData.amount }
                    }
                }
                Item {
                    visible: summary.p.hasPending
                    width: 368
                    height: 24
                    Label { width: 240; color: "#a3261b"; text: summary.p.pendingMethod + " (pending)" }
                    Label { anchors.right: parent.right; font.bold: true; color: "#a3261b"; text: summary.p.pending }
                }
            }

            Rectangle { width: 368; height: 1; color: "#d8dee4" }

            Item {
                width: 368
                height: summary.p.cashRounded ? 56 : 34
                Label {
                    y: 4
                    font.pixelSize: 20
                    font.bold: true
                    text: "Remaining due"
                }
                Label {
                    anchors.right: parent.right
                    y: 0
                    font.pixelSize: 28
                    font.bold: true
                    text: summary.p.remainingDue
                }
                Label {
                    visible: summary.p.cashRounded
                    y: 34
                    font.pixelSize: 15
                    color: "#4a545e"
                    text: "Cash due: " + summary.p.cashDue
                }
            }
        }
    }

    Label {
        y: summaryCard.height + 12
        x: 4
        width: 392
        visible: summary.p.locked
        wrapMode: Text.WordWrap
        font.pixelSize: 16
        font.bold: true
        color: "#a3261b"
        text: summary.p.lockReason
    }

    // One place for both, so a second tap on Reverse payment lands on the safe choice.
    Btn {
        y: 560
        visible: summary.p.canReverse
        width: 400
        height: 64
        size: 20
        danger: !summary.p.reversing
        text: summary.p.reversing ? "Keep payments" : "Reverse payment"
        onTapped: summary.p.reversing ? summary.app.cancelReverse() : summary.app.startReverse()
    }

    Btn {
        y: 632
        width: 400
        height: 64
        size: 24
        text: "Back to the sale"
        enabled: summary.v.count > 0 && !summary.v.entering && !summary.p.locked && !summary.p.unsaved
        onTapped: summary.app.go("sell")
    }
}
