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

    readonly property bool identityTab: screen.s.section === "identity"

    // Left pane section switcher: Receipts & terms (default) and Shop identity.
    Row {
        x: 20
        y: 68
        width: 556
        spacing: 10
        Btn {
            objectName: "shopTabReceipts"
            width: 273
            height: 48
            size: Theme.fontMd
            selected: !screen.identityTab
            text: "Receipts & terms"
            onTapped: screen.app.shop.setSection("receipts")
        }
        Btn {
            objectName: "shopTabIdentity"
            width: 273
            height: 48
            size: Theme.fontMd
            selected: screen.identityTab
            text: "Shop identity"
            onTapped: screen.app.shop.setSection("identity")
        }
    }

    // Left pane (Receipts & terms): shop name, receipt text with field picker, cash rounding, invoice terms.
    Column {
        visible: !screen.identityTab
        x: 20
        y: 124
        width: 556
        spacing: 8

        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Receipt text (supports inserted shop identity fields)" }

        SettingRow {
            height: 54
            label: "Shop name"
            value: screen.s.name || ""
            boldWhenSet: true
            onClicked: screen.app.shop.editShopName()
        }

        SettingRow {
            height: 54
            label: "Receipt header"
            value: screen.s.headerLine1 || ""
            onClicked: screen.app.shop.editReceiptHeader(0)
        }

        SettingRow {
            height: 54
            labelWidth: 210
            label: "Receipt header (line 2)"
            value: screen.s.headerLine2 || ""
            placeholder: "Optional"
            onClicked: screen.app.shop.editReceiptHeader(1)
        }

        SettingRow {
            height: 54
            label: "Receipt footer"
            value: screen.s.footer || ""
            onClicked: screen.app.shop.editReceiptFooter()
        }

        Label {
            width: 556
            font.pixelSize: Theme.fontSm
            color: Theme.textMuted
            text: "Tap any receipt line to edit text or insert shop fields."
        }

        Item { width: 1; height: 4 }

        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Cash rounding (smallest coin)" }

        Row {
            spacing: 11
            Btn { width: 178; height: 54; selected: screen.s.cashStep === 1; text: "Off (1\u00a2)"; onTapped: screen.app.shop.setCashStep(1) }
            Btn { width: 178; height: 54; selected: screen.s.cashStep === 5; text: "5\u00a2"; onTapped: screen.app.shop.setCashStep(5) }
            Btn { width: 178; height: 54; selected: screen.s.cashStep === 10; text: "10\u00a2"; onTapped: screen.app.shop.setCashStep(10) }
        }

        Label {
            width: 556
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontSm
            color: Theme.textMuted
            text: "Applies to new sales, refunds, invoices, and payouts. Active checkouts keep their original rule."
        }

        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Default invoice payment terms" }

        Row {
            spacing: 8
            Repeater {
                model: screen.s.terms || []
                Btn { required property var modelData; width: 133; height: 52; selected: modelData.on; text: modelData.label; onTapped: screen.app.shop.setDefaultInvoiceTerm(modelData.key) }
            }
        }
    }

    // Left pane (Shop identity): structured merchant identity fields entered once and reused across receipts/header.
    Column {
        visible: screen.identityTab
        x: 20
        y: 124
        width: 556
        spacing: 8

        Label {
            width: 556
            font.pixelSize: Theme.fontSm
            color: Theme.textMuted
            text: "Enter shop details once, then reuse them on receipts and clerk headers."
        }

        SettingRow {
            objectName: "shopIdentityFullNameRow"
            height: 68
            labelWidth: 224
            label: "Full name"
            hint: "Default shop name on receipts"
            value: screen.s.name || ""
            boldWhenSet: true
            onClicked: screen.app.shop.editShopName()
        }

        SettingRow {
            objectName: "shopIdentityShortNameRow"
            height: 68
            labelWidth: 224
            label: "Short name"
            hint: "Optional compact clerk header name"
            value: screen.s.shortName || ""
            placeholder: "Uses Full name"
            onClicked: screen.app.shop.editShortName()
        }

        SettingRow {
            objectName: "shopIdentityPhoneRow"
            height: 68
            labelWidth: 224
            label: "Phone"
            hint: "Reusable on receipts as {phone}"
            value: screen.s.phone || ""
            placeholder: "Optional"
            onClicked: screen.app.shop.editPhone()
        }

        SettingRow {
            objectName: "shopIdentityWebsiteRow"
            height: 68
            labelWidth: 224
            label: "Website"
            hint: "Reusable on receipts as {website}"
            value: screen.s.website || ""
            placeholder: "Optional"
            onClicked: screen.app.shop.editWebsite()
        }

        SettingRow {
            objectName: "shopIdentityAddressRow"
            height: 68
            labelWidth: 224
            label: "Address"
            hint: "Reusable on receipts as {address}"
            value: screen.s.address || ""
            placeholder: "Optional"
            onClicked: screen.app.shop.editAddress()
        }

        SettingRow {
            objectName: "shopIdentitySocialRow"
            height: 68
            labelWidth: 224
            label: "Social"
            hint: "Handle or URL, reusable as {social}"
            value: screen.s.social || ""
            placeholder: "Optional"
            onClicked: screen.app.shop.editSocial()
        }
    }

    // Right pane: compact clerk header preview, live thermal receipt preview, and test print action.
    Column {
        x: 604
        y: 68
        width: 400
        spacing: 8

        Label { font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: "Clerk header preview (Short name or Full name)" }

        Rectangle {
            objectName: "shopClerkHeaderPreview"
            width: 400
            height: 46
            radius: Theme.radiusMd
            color: Theme.selected
            border.width: 1
            border.color: Theme.selectedEdge
            clip: true

            Row {
                visible: !!(screen.s.headerLogoSource) && shopHeaderLogoImg.status === Image.Ready
                x: 10
                width: 380
                height: 36
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8
                Rectangle {
                    id: shopHeaderLogoFrame
                    width: 54
                    height: 36
                    radius: Theme.radiusSm
                    color: Theme.surface
                    border.width: 1
                    border.color: Theme.borderSubtle
                    clip: true
                    Image {
                        id: shopHeaderLogoImg
                        anchors.fill: parent
                        anchors.margins: 3
                        fillMode: Image.PreserveAspectFit
                        smooth: true
                        source: screen.s.headerLogoSource || ""
                    }
                }
                Label {
                    width: 318
                    anchors.verticalCenter: parent.verticalCenter
                    color: Theme.textOnDark
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    text: screen.s.clerkName || "Alex"
                }
            }

            Label {
                objectName: "shopClerkHeaderPreviewText"
                visible: !(!!(screen.s.headerLogoSource) && shopHeaderLogoImg.status === Image.Ready)
                x: 12
                width: 376
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.textOnDark
                font.pixelSize: Theme.fontMd
                font.bold: true
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: Theme.fontSm
                elide: Text.ElideMiddle
                text: (screen.s.clerkHeaderName || "Not Another POS") + "  \u00b7  " + (screen.s.clerkName || "Alex")
            }
        }

        Item {
            width: 400
            height: 22
            Label {
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                font.pixelSize: Theme.fontMd
                color: Theme.textMuted
                text: "Live receipt preview"
            }
            Label {
                objectName: "shopPreviewWidthBadge"
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                font.pixelSize: Theme.fontSm
                color: Theme.textSubtle
                text: screen.s.paperColumns === 32 ? "58 mm · 32 cols" : "80 mm · 48 cols"
            }
        }

        Rectangle {
            width: 400
            height: 392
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
