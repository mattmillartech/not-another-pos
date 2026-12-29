pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: componentRoot
    required property Controller app
    property var v: componentRoot.app.view
    Header { app: componentRoot.app; title: componentRoot.v.shop }
    Btn { x: 896; y: 4; width: 120; height: 48; text: componentRoot.app.view.agentPending ? "Admin (" + componentRoot.app.view.agentPending + ")" : "Admin"; onTapped: componentRoot.app.go("admin_home") }
    Rectangle {
        x: 112
        y: 64
        width: 800
        height: 88
        radius: Theme.radiusMd
        color: Theme.warningBanner
        border.color: Theme.danger
        border.width: 2
        visible: !!componentRoot.v.unfinished.clerk
        Label { x: 16; y: 10; width: 540; elide: Text.ElideRight; font.bold: true; color: Theme.danger; text: "Unfinished checkout by " + (componentRoot.v.unfinished.clerk || "") }
        Label { x: 16; y: 34; width: 540; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; text: componentRoot.v.unfinished.text || "" }
        Label { x: 16; y: 58; width: 540; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; text: componentRoot.v.unfinished.todo || "" }
        Btn { x: 576; y: 12; width: 208; height: 64; text: "Admin settles it"; onTapped: componentRoot.app.settleUnfinished() }
    }
    Label {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 164
        font.pixelSize: Theme.fontDisplaySm
        text: "Sign in"
    }
    Grid {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 224
        columns: (componentRoot.v.clerkRows || []).length === 1 ? 1 : 2
        columnSpacing: 20
        rowSpacing: 16
        Repeater {
            model: componentRoot.v.clerkRows || []
            Btn {
                required property var modelData
                width: 380; height: 88; size: 28
                text: modelData
                enabled: !componentRoot.v.unfinished.clerk || componentRoot.v.unfinished.clerk === modelData
                onTapped: componentRoot.app.start(modelData)
            }
        }
    }
    Pager {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 556
        visible: (componentRoot.v.clerkPages || 1) > 1
        buttonWidth: 160; labelWidth: 160; barHeight: 56
        page: componentRoot.v.clerkPage || 0
        pages: componentRoot.v.clerkPages || 1
        onTurned: function(delta) { componentRoot.app.clerkTurn(delta) }
    }
    Message { app: componentRoot.app; x: 112; y: 712; width: 800; horizontalAlignment: Text.AlignHCenter; maximumLineCount: 2 }
}
