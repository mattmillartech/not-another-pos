import QtQuick

Item {
    property var v: app.view
    Header { title: v.shop; bannerRight: 888 }
    Btn { x: 896; y: 4; width: 120; height: 48; text: app.view.agentPending ? "Admin (" + app.view.agentPending + ")" : "Admin"; onTapped: app.go("admin") }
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
        Btn { x: 576; y: 12; width: 208; height: 64; text: "Admin settles it"; onTapped: app.settleUnfinished() }
    }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 160
        spacing: 12
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Who is selling?" }
        Repeater {
            model: v.startClerks || []
            Btn { width: 400; height: 88; size: 28; text: modelData; enabled: !v.unfinished.clerk || v.unfinished.clerk === modelData; onTapped: app.start(modelData) }
        }
        Rectangle {
            width: 560
            height: 216
            radius: 8
            color: "white"
            border.color: "#8b949e"
            visible: (v.clerks || []).length === 0
            Column {
                anchors.centerIn: parent
                width: 512
                spacing: 12
                Label {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    font.pixelSize: 24
                    font.bold: true
                    text: "No active clerks yet"
                }
                Label {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    color: "#4a545e"
                    text: "Open Admin \u2192 Settings \u2192 Staff to add clerks before selling."
                }
                Btn {
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: 240
                    height: 64
                    primary: true
                    text: "Open Admin"
                    onTapped: app.go("admin")
                }
            }
        }
    }
    Pager {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 628
        buttonWidth: 124
        labelWidth: 136
        barHeight: 56
        visible: (v.clerkPages || 1) > 1
        page: v.clerkPage || 0
        pages: v.clerkPages || 1
        onTurned: function(delta) { app.turnClerks(delta) }
    }
    Message { x: 112; y: 712; width: 800; horizontalAlignment: Text.AlignHCenter; maximumLineCount: 2 }
}
