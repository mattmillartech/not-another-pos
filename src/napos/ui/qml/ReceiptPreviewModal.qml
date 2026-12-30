pragma ComponentBehavior: Bound
import QtQuick

// Centered monospace receipt preview modal for saved sales and invoices.
Rectangle {
    id: modal
    required property Controller app
    property var p: modal.app.view.receiptPreview || ({})
    color: Theme.scrimBusy
    MouseArea { anchors.fill: parent }  // block taps behind the modal

    Rectangle {
        anchors.centerIn: parent
        width: 520
        height: 660
        radius: Theme.radiusLg
        color: Theme.canvasBg
        border.color: Theme.selected
        border.width: 2

        Label {
            x: 20
            y: 16
            width: 480
            height: 28
            verticalAlignment: Text.AlignVCenter
            font.pixelSize: Theme.fontTitle
            font.bold: true
            text: modal.p.title || "Receipt"
        }

        Rectangle {
            x: 20
            y: 54
            width: 480
            height: 478
            radius: Theme.radiusLg
            color: Theme.surface
            border.color: Theme.border
            clip: true

            Flickable {
                anchors.fill: parent
                anchors.margins: 16
                contentWidth: width
                contentHeight: receiptCol.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds

                Column {
                    id: receiptCol
                    width: parent.width
                    spacing: 14

                    Image {
                        objectName: "modalReceiptLogo"
                        visible: !!(modal.p.receiptLogoSource)
                        width: Math.min(parent.width, 320)
                        height: visible ? 96 : 0
                        anchors.horizontalCenter: parent.horizontalCenter
                        fillMode: Image.PreserveAspectFit
                        smooth: true
                        source: modal.p.receiptLogoSource || ""
                    }

                    Text {
                        id: receiptText
                        width: parent.width
                        objectName: "modalReceiptPaper"
                        font.family: Theme.receiptFamily
                        font.pixelSize: Theme.fontBodySm
                        lineHeight: 1.4
                        color: Theme.textPrimary
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        text: modal.p.text || ""
                    }

                    BarcodePreview {
                        objectName: "modalReceiptBarcode"
                        width: parent.width
                        code: modal.p.barcode || ""
                        bars: modal.p.barcodeBars || []
                        totalModules: modal.p.barcodeModules || 0
                        barHeight: 44
                    }
                }
            }
        }

        Label {
            x: 20
            y: 540
            width: 480
            height: 32
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
            font.pixelSize: Theme.fontBodySm
            font.bold: true
            color: modal.p.printerAlert ? Theme.danger : Theme.primary
            text: modal.p.printerAlert || modal.p.reprintStatus || ""
        }

        Row {
            x: 20
            y: 580
            spacing: 12

            Btn {
                width: modal.p.canReprint ? 234 : 480
                height: 64
                text: "Close"
                onTapped: modal.app.closeReceiptPreview()
            }
            Btn {
                visible: !!(modal.p.canReprint)
                width: 234
                height: 64
                primary: true
                enabled: !modal.p.printing
                text: modal.p.printing ? "Printing" : "Reprint receipt"
                onTapped: modal.app.reprintReceiptPreview()
            }
        }
    }
}
