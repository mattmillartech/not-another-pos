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
        title: "Shop & branding"
        backText: "Admin"
        onBack: screen.app.go("admin_home")
    }

    // Left pane: shop identity, receipt text, theme/logo entry, and cross-link to operational settings.
    Column {
        x: 20
        y: 74
        width: 556
        spacing: 10

        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Shop identity & receipt text" }

        SettingRow {
            label: "Shop name"
            value: screen.s.name || ""
            boldWhenSet: true
            onClicked: screen.app.shop.editShopName()
        }

        SettingRow {
            label: "Receipt header"
            value: screen.s.headerLine1 || ""
            onClicked: screen.app.shop.editReceiptHeader(0)
        }

        SettingRow {
            height: 56
            labelWidth: 210
            label: "Receipt header (line 2)"
            value: screen.s.headerLine2 || ""
            placeholder: "Optional"
            onClicked: screen.app.shop.editReceiptHeader(1)
        }

        SettingRow {
            label: "Receipt footer"
            value: screen.s.footer || ""
            onClicked: screen.app.shop.editReceiptFooter()
        }

        Item { width: 1; height: 12 }

        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Theme, logo & presentation" }

        Btn {
            objectName: "shopThemeBrandingBtn"
            width: 556
            height: 64
            text: "Theme & branding"
            note: screen.s.brandingSummary || "Classic NAPOS"
            onTapped: screen.app.go("branding")
        }

        Item { width: 1; height: 8 }

        Btn {
            objectName: "shopOperationalSettingsBtn"
            width: 556
            height: 64
            text: "Operational settings"
            note: "Cash rounding, invoice terms, devices & security"
            onTapped: screen.app.go("settings")
        }
    }

    // Right pane: live plain-text receipt preview and test print action.
    Column {
        x: 604
        y: 74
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
            visible: !screen.s.hasPrinter
            width: 400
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
}
