import QtQuick

Item {
    width: 400
    height: 696
    property var v: app.view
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
                    font.pixelSize: 18
                    font.bold: true
                    text: "Original total"
                }
                Label {
                    y: 24
                    font.pixelSize: 15
                    color: "#4a545e"
                    text: p.itemCountText
                }
                Label {
                    anchors.right: parent.right
                    y: 0
                    font.pixelSize: 24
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
                Flickable {
                    visible: p.payments.length > 0 || p.hasPending
                    width: 368
                    height: Math.min(paymentsList.implicitHeight, 140)
                    contentWidth: 368
                    contentHeight: paymentsList.implicitHeight
                    clip: true
                    Column {
                        id: paymentsList
                        width: 368
                        spacing: 6
                        Repeater {
                            model: p.payments
                            Item {
                                width: 368
                                height: 24
                                Label {
                                    width: 240
                                    font.pixelSize: 18
                                    text: modelData.method
                                }
                                Label {
                                    anchors.right: parent.right
                                    font.pixelSize: 18
                                    font.bold: true
                                    text: "\u2212" + modelData.amount
                                }
                            }
                        }
                        Item {
                            visible: p.hasPending
                            width: 368
                            height: 24
                            Label {
                                width: 240
                                font.pixelSize: 18
                                color: "#a3261b"
                                text: "Debit (pending)"
                            }
                            Label {
                                anchors.right: parent.right
                                font.pixelSize: 18
                                font.bold: true
                                color: "#a3261b"
                                text: p.pending
                            }
                        }
                    }
                }
            }

            Rectangle { width: 368; height: 1; color: "#d8dee4" }

            Item {
                width: 368
                height: p.cashRounded ? 56 : 34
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
                    text: p.remainingDue
                }
                Label {
                    visible: p.cashRounded
                    y: 34
                    font.pixelSize: 15
                    color: "#4a545e"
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
        font.pixelSize: 16
        font.bold: true
        color: "#a3261b"
        text: p.hasPending ? "Basket locked while card payment is pending" : "Basket locked after partial payment"
    }

    Column {
        anchors.bottom: parent.bottom
        width: 400
        spacing: 8

        Rectangle {
            visible: p.reversing && p.canReverse
            width: 400
            height: reverseBody.implicitHeight + 24
            radius: 8
            color: "white"
            border.color: "#a3261b"
            border.width: 2

            Column {
                id: reverseBody
                x: 12
                y: 12
                width: 376
                spacing: 8
                Label {
                    width: 376
                    wrapMode: Text.WordWrap
                    font.pixelSize: 16
                    font.bold: true
                    color: "#a3261b"
                    text: "Reverse " + p.paidTotal + " in recorded payments and unlock the basket?"
                }
                Label {
                    width: 376
                    wrapMode: Text.WordWrap
                    font.pixelSize: 15
                    color: "#4a545e"
                    text: "Return any cash or vouchers already taken before editing items."
                }
                Row {
                    spacing: 8
                    Btn {
                        width: 184
                        height: 64
                        size: 18
                        text: "Keep payments"
                        onTapped: app.cancelReverse()
                    }
                    Btn {
                        width: 184
                        height: 64
                        size: 18
                        danger: true
                        text: "Confirm reversal"
                        onTapped: app.confirmReverse()
                    }
                }
            }
        }

        Btn {
            visible: p.canReverse && !p.reversing
            width: 400
            height: 64
            size: 20
            danger: true
            text: "Reverse payment"
            onTapped: app.startReverse()
        }

        Btn {
            width: 400
            height: 64
            size: 24
            text: "Back to the sale"
            enabled: v.count > 0 && !v.entering && !p.locked && !p.unsaved
            onTapped: app.go("sell")
        }
    }
}
