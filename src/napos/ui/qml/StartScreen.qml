import QtQuick

Item {
    property var v: app.view
    Header { title: v.shop }
    Btn { x: 896; y: 4; width: 120; height: 48; text: "Admin"; onTapped: app.go("admin") }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 160
        spacing: 16
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Who is selling?" }
        Repeater {
            model: v.clerks
            Btn { width: 400; height: 88; size: 28; text: modelData; onTapped: app.start(modelData) }
        }
    }
}
