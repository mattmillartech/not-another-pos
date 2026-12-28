import QtQuick

Rectangle {
    id: btn
    property alias text: label.text
    property string rightText: ""
    property string note: ""  // a smaller second line under the words
    property string reason: ""
    readonly property bool showReason: !enabled && reason !== ""
    property bool primary: false
    property bool selected: false
    property bool danger: false
    property bool subtle: false
    property int size: Theme.fontBody
    signal tapped()
    signal pressed()
    width: 120
    height: 56
    radius: Theme.radiusMd
    color: !enabled ? Theme.surfaceDisabled : (danger && selected) ? (area.pressed ? Theme.dangerPressed : Theme.danger) : primary ? Theme.primary : selected ? Theme.selected : area.pressed ? Theme.surfacePressed : subtle ? Theme.surfaceMuted : Theme.surface
    border.color: !enabled ? Theme.border : danger ? Theme.danger : primary || selected ? color : subtle ? Theme.borderSubtle : Theme.border
    border.width: danger ? 2 : 1
    Text {
        id: label
        objectName: "btnLabel"
        textFormat: Text.PlainText
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.right: btn.rightText ? rightLabel.left : parent.right
        anchors.leftMargin: btn.rightText ? 12 : 4
        anchors.rightMargin: btn.rightText ? 8 : 4
        anchors.topMargin: 4
        anchors.bottomMargin: btn.showReason ? reasonLabel.height + 6 : btn.note ? noteLabel.height + 3 : 4
        horizontalAlignment: btn.rightText ? Text.AlignLeft : Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        wrapMode: btn.rightText ? Text.NoWrap : Text.WordWrap
        maximumLineCount: btn.rightText ? 1 : btn.showReason || btn.note ? 2 : 3
        elide: Text.ElideRight
        font.pixelSize: btn.size
        fontSizeMode: btn.rightText ? Text.FixedSize : Text.Fit
        minimumPixelSize: 10
        font.bold: btn.primary || (btn.danger && btn.selected)
        color: !btn.enabled ? Theme.textDisabled : btn.primary || btn.selected ? Theme.textOnDark : btn.danger ? Theme.danger : btn.subtle ? Theme.textMuted : Theme.textPrimary
    }
    Text {
        id: reasonLabel
        visible: btn.showReason
        textFormat: Text.PlainText
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.margins: 4
        height: Math.min(28, Math.round((btn.height - 10) * 0.42))
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.WordWrap
        maximumLineCount: 2
        elide: Text.ElideRight
        font.pixelSize: Theme.fontXs
        fontSizeMode: Text.Fit
        minimumPixelSize: 9
        color: Theme.textSubtle
        text: btn.reason
    }
    Text {
        id: noteLabel
        objectName: "btnNote"
        visible: btn.note !== "" && !btn.showReason
        textFormat: Text.PlainText
        anchors.left: label.left
        anchors.right: label.right
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 3
        height: 17
        horizontalAlignment: label.horizontalAlignment
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        font.pixelSize: Theme.fontXs
        color: !btn.enabled ? Theme.textDisabled : btn.primary || btn.selected ? Theme.textOnDark : Theme.textMuted
        text: btn.note
    }
    Text {
        id: rightLabel
        objectName: "btnRightLabel"
        visible: btn.rightText !== ""
        text: btn.rightText
        textFormat: Text.PlainText
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.rightMargin: 12
        anchors.topMargin: 4
        anchors.bottomMargin: 4
        horizontalAlignment: Text.AlignRight
        verticalAlignment: Text.AlignVCenter
        font.pixelSize: btn.size
        font.bold: btn.primary
        color: label.color
    }
    MouseArea { id: area; anchors.fill: parent; onPressed: btn.pressed(); onClicked: btn.tapped() }
}
