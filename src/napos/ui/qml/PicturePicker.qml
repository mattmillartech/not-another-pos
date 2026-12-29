pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    id: picker
    property var pictures: ({})
    readonly property var pic: picker.pictures || ({})
    property string productName
    property string message

    Rectangle { anchors.fill: parent; color: Theme.canvasBg }
    MouseArea { anchors.fill: parent } // keep taps on the picker until the header's Back or a choice

    Label {
        x: 16; y: 16; width: 990
        text: "Choose a picture for " + picker.productName
        elide: Text.ElideRight
        font.pixelSize: Theme.fontHeading
    }
    Grid {
        x: 16; y: 64; columns: 4; spacing: 8
        Repeater {
            model: picker.visible ? (picker.pic.choices || []) : []
            Rectangle {
                id: delegateItem
                required property var modelData
                required property int index
                width: 242; height: 166; radius: Theme.radiusMd
                color: area.pressed ? Theme.surfacePressed : Theme.surface
                border.color: Theme.border
                Image {
                    x: 8; y: 8; width: 226; height: 120
                    source: delegateItem.modelData.source
                    fillMode: Image.PreserveAspectFit
                }
                Text {
                    x: 8; y: 134; width: 226
                    textFormat: Text.PlainText
                    font.pixelSize: Theme.fontMd
                    elide: Text.ElideRight
                    horizontalAlignment: Text.AlignHCenter
                    text: delegateItem.modelData.name
                }
                MouseArea { id: area; anchors.fill: parent; onClicked: picker.app.choosePicture(delegateItem.modelData.index) }
            }
        }
    }
    Label {
        x: 16; y: 80; width: 992
        visible: (picker.pic.choices || []).length === 0
        text: picker.pic.busy ? "Looking for pictures…"
            : picker.pic.error || "No supported pictures found. Check Pictures or connect a USB drive."
    }
    Pager {
        x: 16; y: 618; barHeight: 64
        page: picker.pic.page !== undefined ? picker.pic.page : 0; pages: picker.pic.pages !== undefined ? picker.pic.pages : 1
        onTurned: function(delta) { picker.app.turnPictures(delta) }
    }
    Btn {
        x: 824; y: 618; width: 184; height: 64
        enabled: !picker.pic.busy
        text: "Look again"
        onTapped: picker.app.lookForPictures()
    }
    Label { x: 16; y: 584; width: 992; color: Theme.danger; text: picker.message }
}
