pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    Header { app: screen.app; title: screen.v.shop }
    Btn { x: 896; y: 4; width: 120; height: 48; text: screen.v.agentPending ? "Admin (" + screen.v.agentPending + ")" : "Admin"; onTapped: screen.app.go("admin") }
    Rectangle {
        x: 112
        y: 64
        width: 800
        height: 88
        radius: 8
        color: "#fff3cd"
        border.color: "#a3261b"
        border.width: 2
        visible: !!screen.v.unfinished.clerk
        Label { x: 16; y: 10; width: 540; elide: Text.ElideRight; font.bold: true; color: "#a3261b"; text: "Unfinished checkout by " + (screen.v.unfinished.clerk || "") }
        Label { x: 16; y: 34; width: 540; elide: Text.ElideRight; font.pixelSize: 16; text: screen.v.unfinished.text || "" }
        Label { x: 16; y: 58; width: 540; elide: Text.ElideRight; font.pixelSize: 16; text: screen.v.unfinished.todo || "" }
        Btn { x: 576; y: 12; width: 208; height: 64; text: "Admin settles it"; onTapped: screen.app.settleUnfinished() }
    }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 160
        spacing: 16
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Who is selling?" }
        Repeater {
            model: screen.v.clerks
            Btn { required property var modelData; width: 400; height: 88; size: 28; text: modelData; enabled: !screen.v.unfinished.clerk || screen.v.unfinished.clerk === modelData; onTapped: screen.app.start(modelData) }
        }
    }
    Message { app: screen.app; x: 112; y: 712; width: 800; horizontalAlignment: Text.AlignHCenter; maximumLineCount: 2 }
}
