pragma ComponentBehavior: Bound
import QtQuick

// Paged touch-friendly currency preset picker overlay used by SetupScreen and ShopScreen.
Rectangle {
    id: picker
    property var p: ({})
    signal cancelled()
    signal chosen(string code)
    signal turned(int delta)
    y: 56
    width: 1024
    height: 712
    color: Theme.canvasBg
    MouseArea { anchors.fill: parent }

    Label {
        x: 20
        y: 16
        width: 780
        height: 52
        verticalAlignment: Text.AlignVCenter
        font.pixelSize: Theme.fontHeading
        font.bold: true
        text: "Choose currency"
    }
    Btn {
        x: 836
        y: 16
        width: 168
        height: 52
        text: "Cancel"
        onTapped: picker.cancelled()
    }

    Label {
        x: 20
        y: 74
        width: 984
        visible: !!picker.p.lockNote
        wrapMode: Text.WordWrap
        font.pixelSize: Theme.fontSm
        color: Theme.textMuted
        text: picker.p.lockNote || ""
    }

    Grid {
        id: currencyGrid
        x: 20
        y: picker.p.lockNote ? 124 : 92
        columns: 3
        spacing: 12
        Repeater {
            model: picker.p.choices || []
            onModelChanged: currencyGrid.forceLayout()
            Btn {
                required property var modelData
                width: 320
                height: 92
                size: 20
                selected: !!modelData.on
                enabled: !!modelData.enabled
                text: modelData.label || ""
                note: modelData.note || ""
                onTapped: picker.chosen(modelData.code)
            }
        }
    }

    Pager {
        x: 20
        y: 628
        visible: (picker.p.pages || 1) > 1
        page: picker.p.page || 0
        pages: picker.p.pages || 1
        onTurned: function(delta) { picker.turned(delta) }
    }
}
