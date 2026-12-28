import QtQuick

// Shop identity, receipt header/footer text, cash rounding, and live receipt preview.
Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var s: v.shopSettings || ({})

    Header { app: screen.app; title: "ADMIN  \u00b7  Shop & receipts"; admin: true; adminNav: true }
    AdminNavBar { app: screen.app; active: "settings" }
    SettingsNav { app: screen.app; active: "shop" }

    // Left pane: shop identity, receipt text, and cash rounding.
    Column {
        x: 192
        y: 120
        width: 444
        spacing: 8

        Label { font.pixelSize: 16; color: "#4a545e"; text: "Shop identity & receipt text" }

        Rectangle {
            width: 444
            height: 56
            radius: 10
            color: shopNameArea.pressed ? "#d5dbe1" : "#ffffff"
            border.color: "#8b949e"
            Label { x: 16; width: 156; anchors.verticalCenter: parent.verticalCenter; color: "#4a545e"; text: "Shop name" }
            Label {
                x: 180
                width: 248
                anchors.verticalCenter: parent.verticalCenter
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                font.bold: !!screen.s.name
                color: screen.s.name ? "#16202a" : "#606060"
                text: screen.s.name || "Not set"
            }
            MouseArea { id: shopNameArea; anchors.fill: parent; onClicked: screen.app.editShopName() }
        }

        Rectangle {
            width: 444
            height: 56
            radius: 10
            color: header1Area.pressed ? "#d5dbe1" : "#ffffff"
            border.color: "#8b949e"
            Label { x: 16; width: 156; anchors.verticalCenter: parent.verticalCenter; color: "#4a545e"; text: "Receipt header" }
            Label {
                x: 180
                width: 248
                anchors.verticalCenter: parent.verticalCenter
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                color: screen.s.headerLine1 ? "#16202a" : "#606060"
                text: screen.s.headerLine1 || "Not set"
            }
            MouseArea { id: header1Area; anchors.fill: parent; onClicked: screen.app.editReceiptHeader(0) }
        }

        Rectangle {
            width: 444
            height: 56
            radius: 10
            color: header2Area.pressed ? "#d5dbe1" : "#ffffff"
            border.color: "#8b949e"
            Label { x: 16; width: 204; anchors.verticalCenter: parent.verticalCenter; color: "#4a545e"; text: "Receipt header (line 2)" }
            Label {
                x: 224
                width: 204
                anchors.verticalCenter: parent.verticalCenter
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                color: screen.s.headerLine2 ? "#16202a" : "#606060"
                text: screen.s.headerLine2 || "Optional"
            }
            MouseArea { id: header2Area; anchors.fill: parent; onClicked: screen.app.editReceiptHeader(1) }
        }

        Rectangle {
            width: 444
            height: 56
            radius: 10
            color: footerArea.pressed ? "#d5dbe1" : "#ffffff"
            border.color: "#8b949e"
            Label { x: 16; width: 156; anchors.verticalCenter: parent.verticalCenter; color: "#4a545e"; text: "Receipt footer" }
            Label {
                x: 180
                width: 248
                anchors.verticalCenter: parent.verticalCenter
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                color: screen.s.footer ? "#16202a" : "#606060"
                text: screen.s.footer || "Not set"
            }
            MouseArea { id: footerArea; anchors.fill: parent; onClicked: screen.app.editReceiptFooter() }
        }

        Item { width: 1; height: 10 }

        Label { font.pixelSize: 16; color: "#4a545e"; text: "Cash rounding (smallest coin)" }

        Row {
            spacing: 9
            Btn { width: 142; height: 56; selected: screen.s.cashStep === 1; text: "Off (1\u00a2)"; onTapped: screen.app.setCashStep(1) }
            Btn { width: 142; height: 56; selected: screen.s.cashStep === 5; text: "5\u00a2"; onTapped: screen.app.setCashStep(5) }
            Btn { width: 142; height: 56; selected: screen.s.cashStep === 10; text: "10\u00a2"; onTapped: screen.app.setCashStep(10) }
        }

        Label {
            width: 444
            wrapMode: Text.WordWrap
            font.pixelSize: 14
            color: "#4a545e"
            text: "Applies to new sales, refunds, invoices, and payouts. Active checkouts keep their original rule."
        }
    }

    // Right pane: live plain-text receipt preview and test print action.
    Column {
        x: 652
        y: 120
        width: 364
        spacing: 10

        Label { font.pixelSize: 16; color: "#4a545e"; text: "Live receipt preview" }

        Rectangle {
            width: 364
            height: 348
            radius: 10
            color: "white"
            border.color: "#8b949e"
            Text {
                anchors.fill: parent
                anchors.margins: 16
                font.family: "monospace"
                font.pixelSize: 15
                lineHeight: 1.4
                color: "#16202a"
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                clip: true
                text: screen.s.preview || ""
            }
        }

        Btn {
            width: 364
            height: 56
            primary: true
            size: 18
            enabled: !!screen.s.hasPrinter && !screen.s.printing
            text: screen.s.printing ? "Printing..." : "Print test receipt"
            onTapped: screen.app.printTestReceipt()
        }

        Label {
            visible: !screen.s.hasPrinter
            width: 364
            wrapMode: Text.WordWrap
            font.pixelSize: 14
            color: "#4a545e"
            text: "Connect a receipt printer in Devices to print a test receipt."
        }
    }

    Label {
        x: 192
        y: 720
        width: 824
        wrapMode: Text.WordWrap
        color: v.messageGood ? "#14633f" : "#a3261b"
        font.bold: true
        text: v.message
    }
}
