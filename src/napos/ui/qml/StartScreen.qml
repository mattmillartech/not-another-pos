import QtQuick

Item {
    property var v: app.view
    Header { title: v.shop }
    Btn { x: 896; y: 4; width: 120; height: 48; text: "Admin"; enabled: !v.saving; onTapped: app.go("admin") }
    Rectangle {
        x: 112
        y: 64
        width: 800
        height: 88
        radius: 8
        color: "#fff3cd"
        border.color: "#a3261b"
        border.width: 2
        visible: !!v.unfinished.clerk
        Label { x: 16; y: 10; width: 540; elide: Text.ElideRight; font.bold: true; color: "#a3261b"; text: "Unfinished checkout by " + (v.unfinished.clerk || "") }
        Label { x: 16; y: 34; width: 540; elide: Text.ElideRight; font.pixelSize: 16; text: v.unfinished.text || "" }
        Label { x: 16; y: 58; width: 540; elide: Text.ElideRight; font.pixelSize: 16; text: v.unfinished.todo || "" }
        Btn { x: 576; y: 12; width: 208; height: 64; text: "Admin settles it"; enabled: !v.saving; onTapped: app.settleUnfinished() }
    }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 160
        spacing: 16
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Who is selling?" }
        Repeater {
            model: v.clerks
            Btn { width: 400; height: 88; size: 28; text: modelData; enabled: !v.saving && (!v.unfinished.clerk || v.unfinished.clerk === modelData); onTapped: app.start(modelData) }
        }
    }
    Label { x: 112; y: 712; width: 800; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; maximumLineCount: 2; color: "#a3261b"; font.bold: true; text: v.message }
}
