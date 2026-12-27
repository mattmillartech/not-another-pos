import QtQuick

Rectangle {
    id: btn
    property alias text: label.text
    property bool primary: false
    property bool selected: false
    property bool danger: false
    property int size: 18
    signal tapped()
    width: 120
    height: 56
    radius: 8
    color: !enabled ? "#e4e4e4" : (danger && selected) ? (area.pressed ? "#871f16" : "#a3261b") : primary ? "#14633f" : selected ? "#1f3b57" : area.pressed ? "#d5dbe1" : "#ffffff"
    border.color: !enabled ? "#8b949e" : danger ? "#a3261b" : primary || selected ? color : "#8b949e"
    border.width: danger ? 2 : 1
    Text {
        id: label
        textFormat: Text.PlainText
        anchors.fill: parent
        anchors.margins: 4
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.WordWrap
        maximumLineCount: 3
        elide: Text.ElideRight
        font.pixelSize: btn.size
        fontSizeMode: Text.Fit
        minimumPixelSize: 10
        font.bold: btn.primary || (btn.danger && btn.selected)
        color: !btn.enabled ? "#606060" : btn.primary || btn.selected ? "#ffffff" : btn.danger ? "#a3261b" : "#16202a"
    }
    MouseArea { id: area; anchors.fill: parent; onClicked: btn.tapped() }
}
