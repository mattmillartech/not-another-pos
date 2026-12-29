pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: box
    property alias text: label.text
    property int size: Theme.fontBody
    property bool bold: false
    width: 120
    height: 56
    radius: Theme.radiusMd
    color: Theme.surfaceMuted
    border.color: Theme.borderSubtle
    Text {
        id: label
        textFormat: Text.PlainText
        anchors.fill: parent
        anchors.margins: 4
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        font.pixelSize: box.size
        fontSizeMode: Text.Fit
        minimumPixelSize: 10
        font.bold: box.bold
        color: Theme.textPrimary
    }
}
