pragma ComponentBehavior: Bound
import QtQuick

// The screen facing the customer. It reads only app.customer and the weight being taken.
Rectangle {
    id: screen
    required property Controller app
    readonly property var c: screen.app.customer
    readonly property var w: screen.app.weighing
    readonly property bool weighingNow: !!w.weighed && c.mode !== "done"
    width: 1024
    height: 768
    color: Theme.windowBg

    Rectangle {
        anchors.centerIn: parent
        width: 1024
        height: 768
        scale: Math.min(parent.width / width, parent.height / height)
        color: Theme.canvasBg
        clip: true

        Rectangle {
            width: parent.width
            height: 96
            color: Theme.selected
            Label { anchors.centerIn: parent; width: 976; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 40; font.bold: true; color: Theme.textOnDark; text: screen.c.shop }
        }

        Label {
            visible: screen.c.mode === "idle" && !screen.weighingNow
            anchors.centerIn: parent
            font.pixelSize: 56
            text: "Welcome"
        }

        Column {
            visible: screen.c.mode === "done"
            anchors.centerIn: parent
            spacing: 24
            Label { width: 976; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 56; font.bold: true; text: "Thank you" }
            Label { width: 976; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 40; text: "Total " + (screen.c.total || "") }
            Label { visible: !!screen.c.hasChange; width: 976; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 72; font.bold: true; text: "Change " + (screen.c.change || "") }
        }

        Column {
            visible: screen.c.mode === "sale"
            x: 24
            y: 112
            width: 976
            spacing: 4
            Label { visible: !!screen.c.earlier; font.pixelSize: 22; color: Theme.textMuted; text: "and " + screen.c.earlier + " earlier" }
            Repeater {
                model: screen.c.lines || []
                Item {
                    id: delegateItem
                    required property var modelData
                    width: 976
                    height: 48
                    Label { y: 8; width: 560; font.pixelSize: 28; text: delegateItem.modelData.name }
                    Label { y: 8; x: 576; width: 200; font.pixelSize: 28; color: Theme.textMuted; text: delegateItem.modelData.quantity }
                    Label { y: 8; anchors.right: parent.right; font.pixelSize: 28; font.bold: true; text: delegateItem.modelData.total }
                }
            }
        }

        // The weight as it is taken, so that the customer can watch it.
        Rectangle {
            visible: screen.weighingNow
            x: 24
            y: 536
            width: 976
            height: 88
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.selected
            Label { x: 16; y: 8; width: 600; font.pixelSize: 24; text: (screen.w.name || "") + "  \u00b7  " + (screen.w.price || "") }
            Label { x: 16; y: 40; font.pixelSize: 32; font.bold: true; text: "Net " + (screen.w.netText || "") }
            Label { anchors.right: parent.right; anchors.rightMargin: 16; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: 44; font.bold: true; text: screen.w.total || "" }
        }

        Rectangle {
            visible: screen.c.mode === "sale"
            x: 24
            y: 640
            width: 976
            height: 112
            color: "transparent"
            Rectangle { width: parent.width; height: 2; color: Theme.borderSubtle }
            Label { y: 16; width: 480; font.pixelSize: 24; color: Theme.textMuted; text: "Subtotal " + (screen.c.subtotal || "") }
            Label { y: 48; width: 480; font.pixelSize: 24; color: Theme.textMuted; text: screen.c.discount || "" }
            Label { y: 80; width: 480; font.pixelSize: 24; color: Theme.textMuted; text: screen.c.tax ? "Tax " + screen.c.tax : "" }
            Label { anchors.right: parent.right; y: 8; font.pixelSize: 64; font.bold: true; text: "Total " + (screen.c.total || "") }
            Label { visible: !!screen.c.paid; anchors.right: parent.right; y: 82; font.pixelSize: 24; text: "Paid " + (screen.c.paid || "") + "  \u00b7  Still to pay " + (screen.c.due || "") }
        }
    }
}
