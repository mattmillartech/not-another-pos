import QtQuick

Rectangle {
    id: box
    property alias text: label.text
    property int size: 18
    property bool bold: false
    width: 120
    height: 56
    radius: 8
    color: "#f4f6f8"
    border.color: "#c3cad1"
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
        color: "#16202a"
    }
}
