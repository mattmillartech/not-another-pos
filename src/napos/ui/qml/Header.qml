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
        width: Math.max(0, banner.x - 32)
        anchors.verticalCenter: parent.verticalCenter
        color: "white"
        font.pixelSize: 22
        fontSizeMode: Text.HorizontalFit
        minimumPixelSize: 16
        font.bold: true
        text: parent.title
    }
    Label {
        id: banner
        readonly property real maxWidth: Math.max(0, parent.bannerRight - 200)
        width: Math.min(implicitWidth, maxWidth)
        x: Math.min(Math.round(parent.bannerCenter - width / 2), parent.bannerRight - width)
        anchors.verticalCenter: parent.verticalCenter
        fontSizeMode: Text.HorizontalFit
        minimumPixelSize: 12
        color: "#ffd76a"
        text: app.view.opening ? "Opening..." : app.view.saving ? "Saving..." : app.view.banner
    }
}
