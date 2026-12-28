import QtQuick

// Centered monospace receipt preview modal for saved sales and invoices.
Rectangle {
    id: modal
    required property var app
    property var p: modal.app.view.receiptPreview || ({})
    color: "#66000000"
    MouseArea { anchors.fill: parent }  // block taps behind the modal

    Rectangle {
        anchors.centerIn: parent
        width: 520
        height: 660
        radius: 12
        color: "#eef1f4"
        border.color: "#1f3b57"
        border.width: 2

        Label {
            x: 20
            y: 16
            width: 480
            height: 28
            verticalAlignment: Text.AlignVCenter
            font.pixelSize: 22
            font.bold: true
            text: modal.p.title || "Receipt"
        }

        Rectangle {
            x: 20
            y: 54
            width: 480
            height: 486
            radius: 10
            color: "white"
            border.color: "#8b949e"
            clip: true

            Flickable {
                anchors.fill: parent
                anchors.margins: 16
                contentWidth: width
                contentHeight: receiptText.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds

                Text {
                    id: receiptText
                    width: parent.width
                    font.family: "monospace"
                    font.pixelSize: 15
                    lineHeight: 1.4
                    color: "#16202a"
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    text: modal.p.text || ""
                }
            }
        }

        Label {
            x: 20
            y: 548
            width: 480
            height: 32
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
            font.pixelSize: 15
            font.bold: true
            color: modal.p.printerAlert ? "#a3261b" : "#14633f"
            text: modal.p.printerAlert || modal.p.reprintStatus || ""
        }

        Row {
            x: 20
            y: 588
            spacing: 12

            Btn {
                width: modal.p.canReprint ? 234 : 480
                height: 56
                text: "Close"
                onTapped: modal.app.closeReceiptPreview()
            }
            Btn {
                visible: !!(modal.p.canReprint)
                width: 234
                height: 56
                primary: true
                enabled: !modal.p.printing
                text: modal.p.printing ? "Printing" : "Reprint receipt"
                onTapped: modal.app.reprintReceiptPreview()
            }
        }
    }
}
