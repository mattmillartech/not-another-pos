import QtQuick

Rectangle {
    property string title: ""
    property bool admin: false
    property real bannerCenter: width / 2
    property real bannerRight: width - 16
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
        text: parent.title
    }
    Label {
        id: banner
        width: Math.min(implicitWidth, Math.max(0, (parent.bannerRight - parent.bannerCenter) * 2))
        x: Math.round(parent.bannerCenter - width / 2)
        anchors.verticalCenter: parent.verticalCenter
        color: "#ffd76a"
        text: app.view.banner
    }
}
