import QtQuick

Rectangle {
    id: header
    required property var app
    property string title: ""
    property bool admin: false
    property real bannerCenter: width / 2
    width: 1024
    height: 56
    color: admin ? "#6b2d0f" : "#1f3b57"
    Label {
        x: 16
        width: banner.x - 32
        anchors.verticalCenter: parent.verticalCenter
        color: "white"
        font.pixelSize: 22
        font.bold: true
        text: header.title
    }
    Label {
        id: banner
        x: Math.round(header.bannerCenter - width / 2)
        anchors.verticalCenter: parent.verticalCenter
        color: "#ffd76a"
        text: header.app.view.banner
    }
}
