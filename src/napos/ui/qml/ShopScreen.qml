pragma ComponentBehavior: Bound
import QtQuick

// Shop identity, receipt header/footer text, cash rounding, invoice terms, and live receipt preview.
Item {
    required property Controller app
    id: screen
    property var v: screen.app.view
    property var s: v.shopSettings || ({})

    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Shop & receipts"
        backText: "Settings"
        onBack: screen.app.go("settings")
    }

    // Left pane: shop identity, currency, receipt text, cash rounding, and invoice terms.
    Column {
        x: 20
        y: 66
        width: 556
        spacing: 6

        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Shop identity & currency" }

        Rectangle {
            width: 556
            height: 48
            radius: Theme.radiusLg
            color: shopNameArea.pressed ? Theme.surfacePressed : Theme.surface
            border.color: Theme.border
            Label { x: 16; width: 150; anchors.verticalCenter: parent.verticalCenter; color: Theme.textMuted; text: "Shop name" }
            Label {
                x: 174
                width: 366
                anchors.verticalCenter: parent.verticalCenter
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                font.bold: !!screen.s.name
                color: screen.s.name ? Theme.textPrimary : Theme.textDisabled
                text: screen.s.name || "Not set"
            }
            MouseArea { id: shopNameArea; anchors.fill: parent; onClicked: screen.app.editShopName() }
        }

        Rectangle {
            objectName: "shopCurrencyRow"
            width: 556
            height: 48
            radius: Theme.radiusLg
            color: currencyRowArea.pressed ? Theme.surfacePressed : Theme.surface
            border.color: Theme.selected
            border.width: 2
            Label { x: 16; width: 120; anchors.verticalCenter: parent.verticalCenter; color: Theme.textMuted; text: "Currency" }
            Label {
                x: 144
                width: 396
                anchors.verticalCenter: parent.verticalCenter
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                font.bold: true
                color: Theme.textPrimary
                text: screen.s.currencySummary || ""
            }
            MouseArea { id: currencyRowArea; anchors.fill: parent; onClicked: screen.app.openCurrencyPicker() }
        }

        Row {
            spacing: 8
            Repeater {
                model: screen.s.currencyPresets || []
                Btn {
                    required property var modelData
                    width: 105
                    height: 48
                    size: 16
                    selected: !!modelData.on
                    enabled: !!modelData.enabled
                    text: modelData.label
                    onTapped: screen.app.chooseCurrency(modelData.code)
                }
            }
            Btn {
                objectName: "moreCurrenciesBtn"
                width: 104
                height: 48
                size: 16
                text: "More..."
                onTapped: screen.app.openCurrencyPicker()
            }
        }

        Label {
            visible: !!screen.s.currencyLockNote
            width: 556
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontXs
            color: Theme.textMuted
            text: screen.s.currencyLockNote || ""
        }

        Rectangle {
            width: 556
            height: 48
            radius: Theme.radiusLg
            color: header1Area.pressed ? Theme.surfacePressed : Theme.surface
            border.color: Theme.border
            Label { x: 16; width: 170; anchors.verticalCenter: parent.verticalCenter; color: Theme.textMuted; text: "Receipt header" }
            Label {
                x: 194
                width: 346
                anchors.verticalCenter: parent.verticalCenter
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                color: screen.s.headerLine1 ? Theme.textPrimary : Theme.textDisabled
                text: screen.s.headerLine1 || "Not set"
            }
            MouseArea { id: header1Area; anchors.fill: parent; onClicked: screen.app.editReceiptHeader(0) }
        }

        Rectangle {
            width: 556
            height: 48
            radius: Theme.radiusLg
            color: header2Area.pressed ? Theme.surfacePressed : Theme.surface
            border.color: Theme.border
            Label { x: 16; width: 210; anchors.verticalCenter: parent.verticalCenter; color: Theme.textMuted; text: "Receipt header (line 2)" }
            Label {
                x: 234
                width: 306
                anchors.verticalCenter: parent.verticalCenter
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                color: screen.s.headerLine2 ? Theme.textPrimary : Theme.textDisabled
                text: screen.s.headerLine2 || "Optional"
            }
            MouseArea { id: header2Area; anchors.fill: parent; onClicked: screen.app.editReceiptHeader(1) }
        }

        Rectangle {
            width: 556
            height: 48
            radius: Theme.radiusLg
            color: footerArea.pressed ? Theme.surfacePressed : Theme.surface
            border.color: Theme.border
            Label { x: 16; width: 170; anchors.verticalCenter: parent.verticalCenter; color: Theme.textMuted; text: "Receipt footer" }
            Label {
                x: 194
                width: 346
                anchors.verticalCenter: parent.verticalCenter
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                color: screen.s.footer ? Theme.textPrimary : Theme.textDisabled
                text: screen.s.footer || "Not set"
            }
            MouseArea { id: footerArea; anchors.fill: parent; onClicked: screen.app.editReceiptFooter() }
        }

        Item { width: 1; height: 4 }

        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Cash rounding (smallest coin)" }

        Row {
            spacing: 11
            Repeater {
                model: screen.s.cashSteps || []
                Btn {
                    required property var modelData
                    width: 178
                    height: 50
                    selected: screen.s.cashStep === modelData.step
                    text: modelData.label
                    onTapped: screen.app.setCashStep(modelData.step)
                }
            }
        }

        Label {
            width: 556
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontXs
            color: Theme.textMuted
            text: "Applies to new sales, refunds, invoices, and payouts. Quick-cash bills and drawer denominations match " + (screen.s.currencyCode || "USD") + "."
        }

        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Default invoice payment terms" }

        Row {
            spacing: 8
            Repeater {
                model: screen.s.terms || []
                Btn { required property var modelData; width: 133; height: 50; selected: modelData.on; text: modelData.label; onTapped: screen.app.setDefaultInvoiceTerm(modelData.key) }
            }
        }
    }

    // Right pane: live plain-text receipt preview and test print action.
    Column {
        x: 604
        y: 66
        width: 400
        spacing: 12

        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Live receipt preview" }

        Rectangle {
            width: 400
            height: 416
            radius: Theme.radiusLg
            color: Theme.surface
            border.color: Theme.border
            clip: true

            Flickable {
                anchors.fill: parent
                anchors.margins: 20
                contentWidth: width
                contentHeight: shopPreviewCol.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds

                Column {
                    id: shopPreviewCol
                    width: parent.width
                    spacing: 12

                    Text {
                        width: parent.width
                        objectName: "shopReceiptPaper"
                        font.family: Theme.receiptFamily
                        font.pixelSize: 12  // 48 fixed-width columns inside the 360 px paper area
                        lineHeight: 1.4
                        color: Theme.textPrimary
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        text: screen.s.preview || ""
                    }

                    BarcodePreview {
                        objectName: "shopReceiptBarcode"
                        width: parent.width
                        code: screen.s.barcode || ""
                        bars: screen.s.barcodeBars || []
                        totalModules: screen.s.barcodeModules || 0
                        barHeight: 36
                    }
                }
            }
        }

        Btn {
            width: 400
            height: 64
            primary: true
            size: 18
            enabled: !!screen.s.hasPrinter && !screen.s.printing
            text: screen.s.printing ? "Printing..." : "Print test receipt"
            onTapped: screen.app.printTestReceipt()
        }

        Label {
            width: 400
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontSm
            color: Theme.textMuted
            text: screen.s.printerNote || ""
        }

        Label {
            visible: !screen.s.hasPrinter
            width: 400
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontSm
            color: Theme.textMuted
            text: "Connect a receipt printer in Devices to print a test receipt."
        }
    }

    Label {
        x: 20
        y: 720
        width: 984
        wrapMode: Text.WordWrap
        color: screen.v.messageGood ? Theme.primary : Theme.danger
        font.bold: true
        text: screen.v.message
    }

    CurrencyPicker {
        app: screen.app
        visible: !!(screen.s.currencyPicker && screen.s.currencyPicker.open)
        p: screen.s.currencyPicker || ({})
    }
}
