import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    Header { app: componentRoot.app; title: v.shop + "  \u00b7  " + v.clerk }
    Message { app: componentRoot.app; x: 32; y: 736; width: 960; horizontalAlignment: Text.AlignHCenter; maximumLineCount: 1 }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 72
        // In the demo the devices only pretend, and the screen has to say so.
        Label { visible: !!v.saved.simulated; anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: v.saved.simulated || "" }
        spacing: 12
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontDisplaySm; text: "Sale " + (v.saved.receipt || "") + " done" }
        Label {
            objectName: "savedChangeHero"
            visible: !!v.saved.hasChange
            anchors.horizontalCenter: parent.horizontalCenter
            font.pixelSize: Theme.fontChange
            font.bold: true
            text: "Change " + (v.saved.change || "")
        }
        Label {
            objectName: "savedOutcomeHero"
            visible: !v.saved.hasChange
            anchors.horizontalCenter: parent.horizontalCenter
            font.pixelSize: Theme.fontDisplayLg
            font.bold: true
            text: v.saved.invoice ? "Invoice recorded" : "Paid in full"
        }
        Label {
            visible: !!v.saved.invoice
            width: 960
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontLg
            color: Theme.textPrimary
            text: v.saved.invoice || ""
        }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontHeading; text: "Total " + (v.saved.total || "") }
        Label {
            visible: !!(v.saved.customer)
            anchors.horizontalCenter: parent.horizontalCenter
            font.pixelSize: Theme.fontBody
            color: Theme.textSecondary
            text: "Customer: " + (v.saved.customer || "")
        }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: deviceAlerts.height + 20
            visible: !!(v.saved.printerAlert || v.saved.drawerAlert || v.saved.reprintStatus)
            radius: Theme.radiusMd
            color: (v.saved.printerAlert || v.saved.drawerAlert) ? Theme.warningSurface : Theme.successSurface
            border.color: (v.saved.printerAlert || v.saved.drawerAlert) ? Theme.warningBorder : Theme.successBorder
            Column {
                id: deviceAlerts
                x: 16; y: 10; width: 688; spacing: 4
                Label {
                    visible: !!v.saved.printerAlert
                    width: 688
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: Theme.warningText
                    text: v.saved.printerAlert || ""
                }
                Label {
                    visible: !!v.saved.drawerAlert
                    width: 688
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: Theme.warningText
                    text: v.saved.drawerAlert || ""
                }
                Label {
                    visible: !!v.saved.reprintStatus
                    width: 688
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: Theme.successText
                    text: v.saved.reprintStatus || ""
                }
            }
        }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: saleLines.height + 20
            visible: !!(v.saved.items && v.saved.items.length > 0)
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle
            Column {
                id: saleLines
                x: 16; y: 10; width: 688; spacing: 6
                Repeater {
                    model: v.saved.items || []
                    Column {
                        width: 688
                        spacing: 2
                        Item {
                            width: 688
                            height: Math.max(itemLabel.implicitHeight, itemPrice.implicitHeight)
                            Label {
                                id: itemLabel
                                objectName: "receiptItemLabel"
                                anchors.left: parent.left
                                anchors.right: itemPrice.left
                                anchors.rightMargin: 16
                                anchors.verticalCenter: parent.verticalCenter
                                elide: Text.ElideRight
                                font.pixelSize: Theme.fontMd
                                color: Theme.textPrimary
                                text: modelData.label || ""
                            }
                            Label {
                                id: itemPrice
                                objectName: "receiptItemPrice"
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                horizontalAlignment: Text.AlignRight
                                font.pixelSize: Theme.fontMd
                                font.features: ({ "tnum": 1 })
                                color: Theme.textPrimary
                                text: modelData.price || ""
                            }
                        }
                        Label {
                            visible: !!modelData.note
                            x: 16
                            width: 672
                            elide: Text.ElideRight
                            font.pixelSize: Theme.fontBodySm
                            color: Theme.textMuted
                            text: modelData.note ? "Note: " + modelData.note : ""
                        }
                    }
                }
                Label { visible: !!v.saved.more; width: 688; font.pixelSize: Theme.fontMd; font.bold: true; text: v.saved.more || "" }
                Label {
                    objectName: "savedSaleNote"
                    visible: !!v.saved.saleNote
                    width: 688
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    text: v.saved.saleNote ? "Note: " + v.saved.saleNote : ""
                }
            }
        }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 16
            Btn {
                visible: !!v.saved.canReprint
                width: 240
                height: 80
                size: 22
                text: v.saved.printing ? "Printing" : "Reprint receipt"
                enabled: !v.saved.printing
                onTapped: componentRoot.app.reprintReceipt()
            }
            Btn {
                width: 320
                height: 80
                primary: true
                size: 26
                text: "New sale"
                onTapped: componentRoot.app.newSale()
            }
        }
    }
}
