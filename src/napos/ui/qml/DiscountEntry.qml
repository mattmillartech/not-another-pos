import QtQuick

Item {
    id: root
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
        Btn { width: 160; selected: !root.byAmount; text: "Percent"; onTapped: app.discountByAmount(false) }
        Btn { width: 160; selected: root.byAmount; text: "Amount"; onTapped: app.discountByAmount(true) }
    }
    Row {
        spacing: 8
        visible: root.enteringValue && root.chooseKind && root.line
        Btn { width: 192; selected: root.kind === "percent"; text: "Percent off"; onTapped: app.discountKind("percent") }
        Btn { width: 192; selected: root.kind === "amount"; text: "Amount off"; onTapped: app.discountKind("amount") }
        Btn { width: 192; selected: root.kind === "override"; text: "Set price"; onTapped: app.discountKind("override") }
    }
    Label {
        y: 64
        font.pixelSize: 48
        text: !root.enteringValue
            ? (root.entry || "-")
            : root.kind === "override"
                ? "$" + (root.entry || "0") + root.unit
                : root.byAmount
                    ? "$" + (root.entry || "0")
                    : (root.entry || "0") + "%"
    }
    Keypad { y: root.keypadY }
}
