pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic as Controls

// Shop identity, receipt header/footer text, cash rounding, invoice terms, and live receipt preview.
Item {
    required property Controller app
    id: screen
    property var st: screen.app.status
    property var s: screen.app.shop.view
    property bool ready: false
    readonly property string receiptFooter: screen.s.footer || ""

    Component.onCompleted: screen.ready = true
    onReceiptFooterChanged: {
        if (screen.ready) {
            previewFlick.scrollToBottomPending = true
            Qt.callLater(previewFlick.scrollToBottom)
        }
    }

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

        SettingRow {
            height: 48
            padX: 16
            labelWidth: 150
            label: "Shop name"
            value: screen.s.name || ""
            boldWhenSet: true
            onClicked: screen.app.shop.editShopName()
        }

        SettingRow {
            objectName: "shopCurrencyRow"
            height: 48
            padX: 16
            labelWidth: 120
            border.color: Theme.selected
            border.width: 2
            label: "Currency"
            value: screen.s.currencySummary || ""
            placeholder: ""
            boldWhenSet: true
            onClicked: screen.app.shop.openCurrencyPicker()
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
                    onTapped: screen.app.shop.chooseCurrency(modelData.code)
                }
            }
            Btn {
                objectName: "moreCurrenciesBtn"
                width: 104
                height: 48
                size: 16
                text: "More..."
                onTapped: screen.app.shop.openCurrencyPicker()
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

        SettingRow {
            height: 48
            padX: 16
            label: "Receipt header"
            value: screen.s.headerLine1 || ""
            onClicked: screen.app.shop.editReceiptHeader(0)
        }

        SettingRow {
            height: 48
            padX: 16
            labelWidth: 210
            label: "Receipt header (line 2)"
            value: screen.s.headerLine2 || ""
            placeholder: "Optional"
            onClicked: screen.app.shop.editReceiptHeader(1)
        }

        SettingRow {
            height: 48
            padX: 16
            label: "Receipt footer"
            value: screen.s.footer || ""
            onClicked: screen.app.shop.editReceiptFooter()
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
                    onTapped: screen.app.shop.setCashStep(modelData.step)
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
                Btn { required property var modelData; width: 133; height: 50; selected: modelData.on; text: modelData.label; onTapped: screen.app.shop.setDefaultInvoiceTerm(modelData.key) }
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
                id: previewFlick
                objectName: "shopPreviewFlickable"
                property bool scrollToBottomPending: false

                function applyScroll() {
                    const maxY = Math.max(0, contentHeight - height)
                    if (scrollToBottomPending) {
                        contentY = maxY
                        scrollToBottomPending = false
                    } else if (contentY > maxY) {
                        contentY = maxY
                    } else if (contentY < 0) {
                        contentY = 0
                    }
                }

                function scrollToBottom() {
                    shopPreviewCol.forceLayout()
                    applyScroll()
                }

                anchors.fill: parent
                anchors.leftMargin: 14
                anchors.topMargin: 20
                anchors.bottomMargin: 20
                anchors.rightMargin: 8
                contentWidth: width
                contentHeight: shopPreviewCol.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                onContentHeightChanged: applyScroll()
                onHeightChanged: applyScroll()

                Column {
                    id: shopPreviewCol
                    width: previewFlick.width - 16
                    spacing: 12

                    Image {
                        objectName: "shopReceiptLogo"
                        visible: !!(screen.s.receiptLogoSource)
                        width: Math.min(parent.width, 280)
                        height: visible ? 84 : 0
                        anchors.horizontalCenter: parent.horizontalCenter
                        fillMode: Image.PreserveAspectFit
                        smooth: true
                        source: screen.s.receiptLogoSource || ""
                    }

                    Text {
                        id: previewText
                        objectName: "shopReceiptPaper"
                        width: parent.width
                        font.family: Theme.receiptFamily
                        font.pixelSize: 12  // 48 fixed-width columns inside the 362 px paper area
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

                Controls.ScrollBar.vertical: Controls.ScrollBar {
                    id: previewScrollBar
                    objectName: "shopPreviewScrollBar"
                    policy: previewFlick.contentHeight > previewFlick.height
                            ? Controls.ScrollBar.AlwaysOn
                            : Controls.ScrollBar.AlwaysOff
                    implicitWidth: 10
                    contentItem: Rectangle {
                        implicitWidth: 6
                        radius: width / 2
                        color: previewScrollBar.pressed ? Theme.selected : Theme.border
                    }
                    background: Rectangle {
                        implicitWidth: 10
                        radius: width / 2
                        color: Theme.surfaceMuted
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
            onTapped: screen.app.shop.printTestReceipt()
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
        color: screen.st.messageGood ? Theme.primary : Theme.danger
        font.bold: true
        text: screen.st.message
    }

    CurrencyPicker {
        visible: !!(screen.s.currencyPicker && screen.s.currencyPicker.open)
        p: screen.s.currencyPicker || ({})
        onCancelled: screen.app.shop.closeCurrencyPicker()
        onChosen: function(code) { screen.app.shop.chooseCurrency(code) }
        onTurned: function(delta) { screen.app.shop.turnCurrencyPicker(delta) }
    }
}
