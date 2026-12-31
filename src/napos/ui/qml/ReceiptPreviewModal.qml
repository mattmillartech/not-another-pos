pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic as Controls

// Centered monospace receipt preview modal for saved sales and invoices.
ModalOverlay {
    id: modal
    required property Controller app
    property var p: modal.app.view.receiptPreview || ({})
    readonly property string mode: modal.p.mode || "standard"
    onModeChanged: receiptFlick.contentY = 0
    dialogWidth: 520
    dialogHeight: 660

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

    Row {
        objectName: "receiptPreviewModeRow"
        x: 20
        y: 52
        spacing: 12

        Btn {
            width: 234
            height: 56
            selected: modal.mode !== "gift"
            text: "Receipt"
            onTapped: modal.app.setReceiptPreviewMode("standard")
        }
        Btn {
            width: 234
            height: 56
            selected: modal.mode === "gift"
            text: "Gift receipt"
            onTapped: modal.app.setReceiptPreviewMode("gift")
        }
    }

    Rectangle {
        x: 20
        y: 120
        width: 480
        height: 412
        radius: Theme.radiusLg
        color: Theme.surface
        border.color: Theme.border
        clip: true

        Flickable {
            id: receiptFlick
            objectName: "receiptPreviewFlickable"
            anchors.fill: parent
            anchors.leftMargin: 16
            anchors.topMargin: 16
            anchors.bottomMargin: 16
            anchors.rightMargin: 8
            contentWidth: width
            contentHeight: receiptCol.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            Column {
                id: receiptCol
                width: receiptFlick.width - 16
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
                    objectName: "modalReceiptPaper"
                    width: parent.width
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

            Controls.ScrollBar.vertical: Controls.ScrollBar {
                id: receiptScrollBar
                objectName: "receiptPreviewScrollBar"
                policy: receiptFlick.contentHeight > receiptFlick.height
                        ? Controls.ScrollBar.AlwaysOn
                        : Controls.ScrollBar.AlwaysOff
                implicitWidth: 10
                contentItem: Rectangle {
                    implicitWidth: 6
                    radius: width / 2
                    color: receiptScrollBar.pressed ? Theme.selected : Theme.border
                }
                background: Rectangle {
                    implicitWidth: 10
                    radius: width / 2
                    color: Theme.surfaceMuted
                }
            }
        }
    }

    Label {
        x: 20
        y: 540
        width: 480
        height: 32
        horizontalAlignment: Text.AlignHCenter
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
            text: modal.p.printing ? "Printing" : (modal.mode === "gift" ? "Print gift receipt" : "Reprint receipt")
            onTapped: modal.app.reprintReceiptPreview()
        }
    }
}
