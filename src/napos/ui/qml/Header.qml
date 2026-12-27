import QtQuick

Rectangle {
    id: header
    required property var app
    property string title: ""
    property bool admin: false
    property real bannerCenter: width / 2
    property real bannerRight: width - 16
    width: 1024
    height: 56
    color: admin ? "#6b2d0f" : "#1f3b57"
    Label {
        x: 16
        width: Math.max(0, banner.x - 32)
        anchors.verticalCenter: parent.verticalCenter
        color: "white"
        font.pixelSize: 22
        fontSizeMode: Text.HorizontalFit
        minimumPixelSize: 16
        font.bold: true
        text: header.title
    }
    Label {
        id: banner
        readonly property real maxWidth: Math.max(0, header.bannerRight - 200)
        width: Math.min(implicitWidth, maxWidth)
        x: Math.min(Math.round(header.bannerCenter - width / 2), header.bannerRight - width)
        anchors.verticalCenter: parent.verticalCenter
        fontSizeMode: Text.HorizontalFit
        minimumPixelSize: 12
        color: "#ffd76a"
        text: header.app.view.banner
    }
}
