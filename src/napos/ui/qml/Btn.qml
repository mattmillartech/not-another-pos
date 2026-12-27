import QtQuick

Rectangle {
    id: btn
    property alias text: label.text
    property string reason: ""
    readonly property bool showReason: !enabled && reason !== ""
    property bool primary: false
    property bool selected: false
    property bool danger: false
    property int size: 18
    signal tapped()
    width: 120
    height: 56
    radius: 8
    color: !enabled ? "#e4e4e4" : primary ? "#14633f" : selected ? "#1f3b57" : area.pressed ? "#d5dbe1" : "#ffffff"
    border.color: !enabled ? "#8b949e" : danger ? "#a3261b" : primary || selected ? color : "#8b949e"
    border.width: danger ? 2 : 1
    Column {
        anchors.centerIn: parent
        width: parent.width - 8
        spacing: 2
        Text {
            id: label
            textFormat: Text.PlainText
            width: parent.width
            height: btn.showReason ? Math.min(btn.size + 8, Math.round((btn.height - 10) * 0.56)) : btn.height - 8
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            wrapMode: Text.WordWrap
            maximumLineCount: btn.showReason ? 2 : 3
            elide: Text.ElideRight
            font.pixelSize: btn.size
            fontSizeMode: Text.Fit
            minimumPixelSize: 10
            font.bold: btn.primary
            color: !btn.enabled ? "#606060" : btn.primary || btn.selected ? "#ffffff" : btn.danger ? "#a3261b" : "#16202a"
        }
        Text {
            id: reasonLabel
            visible: btn.showReason
            textFormat: Text.PlainText
            width: parent.width
            height: Math.min(28, Math.round((btn.height - 10) * 0.42))
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
            font.pixelSize: 12
            fontSizeMode: Text.Fit
            minimumPixelSize: 9
            color: "#5b6670"
            text: btn.reason
        }
    }
    MouseArea { id: area; anchors.fill: parent; onClicked: btn.tapped() }
}
