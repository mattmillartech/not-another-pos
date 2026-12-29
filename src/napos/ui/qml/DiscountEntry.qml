pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    id: root
    width: 328
    property bool enteringValue: false
    property bool chooseKind: true
    property bool byAmount: false
    property bool line: false
    property string kind: ""
    property string unit: ""
    property string entry: ""
    property int keypadY: 144

    Row {
        spacing: 8
        visible: root.enteringValue && root.chooseKind && !root.line
        Btn { width: 160; selected: !root.byAmount; text: "Percent"; onTapped: root.app.discountByAmount(false) }
        Btn { width: 160; selected: root.byAmount; text: "Amount"; onTapped: root.app.discountByAmount(true) }
    }
    Row {
        spacing: 8
        visible: root.enteringValue && root.chooseKind && root.line
        Btn { width: 192; selected: root.kind === "percent"; text: "Percent off"; onTapped: root.app.discountKind("percent") }
        Btn { width: 192; selected: root.kind === "amount"; text: "Amount off"; onTapped: root.app.discountKind("amount") }
        Btn { width: 192; selected: root.kind === "override"; text: "Set price"; onTapped: root.app.discountKind("override") }
    }
    Label {
        y: 64
        width: root.width > 328 ? 280 : root.width
        font.pixelSize: Theme.fontDisplayLg
        fontSizeMode: Text.HorizontalFit
        minimumPixelSize: 28
        text: !root.enteringValue
            ? (root.entry || "-")
            : root.kind === "override"
                ? ((root.app.view.currency && root.app.view.currency.entry) || "") + root.unit
                : root.byAmount
                    ? ((root.app.view.currency && root.app.view.currency.entry) || "")
                    : (root.entry || "0") + "%"
    }
    Keypad { app: root.app; x: Math.round((root.width - 328) / 2); y: root.keypadY; allowDecimal: root.enteringValue && (root.byAmount || root.kind === "override" ? !!(root.app.view.currency && root.app.view.currency.allowDecimal) : true) }
}
