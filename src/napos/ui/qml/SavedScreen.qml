pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: componentRoot
    required property Controller app
    property var v: componentRoot.app.view
    readonly property string receiptId: (v.saved && v.saved.receipt !== undefined) ? String(v.saved.receipt) : ""
    onReceiptIdChanged: savedFlickable.contentY = 0

    Header { id: header; app: componentRoot.app; title: componentRoot.v.shop + "  \u00b7  " + componentRoot.v.clerk }

    Flickable {
        id: savedFlickable
        objectName: "savedFlickable"
        anchors.top: header.bottom
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: footer.top
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        contentWidth: width
        contentHeight: contentColumn.implicitHeight

        Column {
            id: contentColumn
            width: savedFlickable.width
            topPadding: 16
            bottomPadding: 16
            spacing: 12
            // In the demo the devices only pretend, and the screen has to say so.
            Label { visible: !!componentRoot.v.saved.simulated; anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: componentRoot.v.saved.simulated || "" }
            Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontDisplaySm; text: "Sale " + (componentRoot.v.saved.receipt || "") + " done" }
            Label {
                objectName: "savedChangeHero"
                visible: !!componentRoot.v.saved.hasChange
                anchors.horizontalCenter: parent.horizontalCenter
                font.pixelSize: Theme.fontChange
                font.bold: true
                text: "Change " + (componentRoot.v.saved.change || "")
            }
            Label {
                objectName: "savedOutcomeHero"
                visible: !componentRoot.v.saved.hasChange
                anchors.horizontalCenter: parent.horizontalCenter
                font.pixelSize: Theme.fontDisplayLg
                font.bold: true
                text: componentRoot.v.saved.invoice ? "Invoice recorded" : "Paid in full"
            }
            Label {
                visible: !!componentRoot.v.saved.invoice
                anchors.horizontalCenter: parent.horizontalCenter
                width: 960
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontLg
                color: Theme.textPrimary
                text: componentRoot.v.saved.invoice || ""
            }
            Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontHeading; text: "Total " + (componentRoot.v.saved.total || "") }
            Label {
                visible: !!(componentRoot.v.saved.customer)
                anchors.horizontalCenter: parent.horizontalCenter
                font.pixelSize: Theme.fontBody
                color: Theme.textSecondary
                text: "Customer: " + (componentRoot.v.saved.customer || "")
            }
            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                width: 720
                height: deviceAlerts.height + 20
                visible: !!(componentRoot.v.saved.printerAlert || componentRoot.v.saved.drawerAlert || componentRoot.v.saved.reprintStatus)
                radius: Theme.radiusMd
                color: (componentRoot.v.saved.printerAlert || componentRoot.v.saved.drawerAlert) ? Theme.warningSurface : Theme.successSurface
                border.color: (componentRoot.v.saved.printerAlert || componentRoot.v.saved.drawerAlert) ? Theme.warningBorder : Theme.successBorder
                Column {
                    id: deviceAlerts
                    x: 16; y: 10; width: 688; spacing: 4
                    Label {
                        visible: !!componentRoot.v.saved.printerAlert
                        width: 688
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontMd
                        font.bold: true
                        color: Theme.warningText
                        text: componentRoot.v.saved.printerAlert || ""
                    }
                    Label {
                        visible: !!componentRoot.v.saved.drawerAlert
                        width: 688
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontMd
                        font.bold: true
                        color: Theme.warningText
                        text: componentRoot.v.saved.drawerAlert || ""
                    }
                    Label {
                        visible: !!componentRoot.v.saved.reprintStatus
                        width: 688
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontMd
                        font.bold: true
                        color: Theme.successText
                        text: componentRoot.v.saved.reprintStatus || ""
                    }
                }
            }
            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                width: 720
                height: saleLines.height + 20
                visible: !!(componentRoot.v.saved.items && componentRoot.v.saved.items.length > 0)
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.borderSubtle
                Column {
                    id: saleLines
                    x: 16; y: 10; width: 688; spacing: 6
                    Repeater {
                        model: componentRoot.v.saved.items || []
                        Column {
                            id: delegateItem
                            required property var modelData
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
                                    text: delegateItem.modelData.label || ""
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
                                    text: delegateItem.modelData.price || ""
                                }
                            }
                            Label {
                                visible: !!delegateItem.modelData.note
                                x: 16
                                width: 672
                                elide: Text.ElideRight
                                font.pixelSize: Theme.fontBodySm
                                color: Theme.textMuted
                                text: delegateItem.modelData.note ? "Note: " + delegateItem.modelData.note : ""
                            }
                        }
                    }
                    Label { visible: !!componentRoot.v.saved.more; width: 688; font.pixelSize: Theme.fontMd; font.bold: true; text: componentRoot.v.saved.more || "" }
                    Label {
                        objectName: "savedSaleNote"
                        visible: !!componentRoot.v.saved.saleNote
                        width: 688
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontBodySm
                        color: Theme.textMuted
                        text: componentRoot.v.saved.saleNote ? "Note: " + componentRoot.v.saved.saleNote : ""
                    }
                }
            }
        }
    }

    Rectangle {
        id: scrollThumb
        objectName: "savedScrollThumb"
        visible: savedFlickable.contentHeight > savedFlickable.height
        anchors.right: savedFlickable.right
        anchors.rightMargin: 6
        width: 6
        radius: 3
        color: Theme.borderSubtle
        readonly property real trackPadding: 8
        readonly property real trackHeight: Math.max(0, savedFlickable.height - trackPadding * 2)
        readonly property real maxScroll: Math.max(1, savedFlickable.contentHeight - savedFlickable.height)
        height: visible ? Math.max(32, Math.round(trackHeight * (savedFlickable.height / savedFlickable.contentHeight))) : 0
        y: savedFlickable.y + trackPadding + Math.round(
            Math.max(0, Math.min(1, savedFlickable.contentY / maxScroll)) * Math.max(0, trackHeight - height)
        )
    }

    Rectangle {
        id: footer
        objectName: "savedFooter"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 132
        color: Theme.canvasBg

        Rectangle {
            id: footerDivider
            objectName: "savedFooterDivider"
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            height: 1
            color: Theme.divider
            visible: savedFlickable.contentHeight > savedFlickable.height
                && savedFlickable.contentY + savedFlickable.height < savedFlickable.contentHeight - 1
        }

        ScrollButtons {
            x: 12
            y: 12
            height: 80
            width: parent.width - 24
            subject: "Sale"
            viewport: savedFlickable
        }
        Row {
            id: actionRow
            objectName: "savedActionRow"
            anchors.horizontalCenter: parent.horizontalCenter
            y: 12
            spacing: 16
            Btn {
                visible: !!componentRoot.v.saved.canReprint
                width: 220
                height: 80
                size: 22
                text: componentRoot.v.saved.printing ? "Printing" : "Reprint receipt"
                enabled: !componentRoot.v.saved.printing
                onTapped: componentRoot.app.reprintReceipt()
            }
            Btn {
                visible: !!componentRoot.v.saved.canReprint
                width: 220
                height: 80
                size: 22
                text: componentRoot.v.saved.printing ? "Printing" : "Gift receipt"
                enabled: !componentRoot.v.saved.printing
                onTapped: componentRoot.app.printGiftReceipt()
            }
            Btn {
                width: 280
                height: 80
                primary: true
                size: 26
                text: "New sale"
                onTapped: componentRoot.app.newSale()
            }
        }

        Message {
            id: statusMessage
            objectName: "savedMessage"
            app: componentRoot.app
            x: 32
            y: 100
            width: 960
            horizontalAlignment: Text.AlignHCenter
            maximumLineCount: 1
        }
    }
}
