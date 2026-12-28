import QtQuick

Item {
    required property var app
    id: picker
    property var pictures
    property string productName
    property bool hasPicture: false
    property bool confirmingRemove: false
    property string message

    Rectangle { anchors.fill: parent; color: Theme.canvasBg }
    MouseArea { anchors.fill: parent } // keep taps on the picker until Back or a choice

    Header { app: picker.app; title: "ADMIN  ·  Product picture"; admin: true; bannerRight: 840 }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back"; onTapped: picker.app.closePictures() }
    Label {
        x: 16; y: 64; height: 48
        width: picker.hasPicture ? (picker.confirmingRemove ? 632 : 796) : 990
        verticalAlignment: Text.AlignVCenter
        text: "Choose a picture for " + picker.productName
        elide: Text.ElideRight
        font.pixelSize: Theme.fontHeading
    }
    Btn {
        x: 824; y: 64; width: 184; height: 48
        danger: true
        visible: picker.hasPicture && !picker.confirmingRemove
        text: "Remove picture"
        onTapped: picker.app.askRemovePicture()
    }
    // Keep it takes the exact slot of Remove picture, so a double tap keeps the photo.
    Btn {
        x: 660; y: 64; width: 156; height: 48
        danger: true
        selected: true
        visible: picker.hasPicture && picker.confirmingRemove
        text: "Remove it"
        onTapped: picker.app.confirmRemovePicture()
    }
    Btn {
        x: 824; y: 64; width: 184; height: 48
        visible: picker.hasPicture && picker.confirmingRemove
        text: "Keep it"
        onTapped: picker.app.cancelRemovePicture()
    }
    Grid {
        x: 16; y: 120; columns: 4; spacing: 8
        Repeater {
            model: picker.visible ? picker.pictures.choices : []
            Rectangle {
                width: 242; height: 166; radius: Theme.radiusMd
                color: area.pressed ? Theme.surfacePressed : Theme.surface
                border.color: Theme.border
                Image {
                    x: 8; y: 8; width: 226; height: 120
                    source: modelData.source
                    fillMode: Image.PreserveAspectFit
                }
                Text {
                    x: 8; y: 134; width: 226
                    textFormat: Text.PlainText
                    font.pixelSize: Theme.fontMd
                    elide: Text.ElideRight
                    horizontalAlignment: Text.AlignHCenter
                    text: modelData.name
                }
                MouseArea { id: area; anchors.fill: parent; onClicked: picker.app.choosePicture(modelData.index) }
            }
        }
    }
    Label {
        x: 16; y: 136; width: 992
        visible: picker.pictures.choices.length === 0
        text: picker.pictures.busy ? "Looking for pictures…"
            : picker.pictures.error || "No supported pictures found. Check Pictures or connect a USB drive."
    }
    Pager {
        x: 16; y: 674; barHeight: 64
        page: picker.pictures.page; pages: picker.pictures.pages
        onTurned: function(delta) { picker.app.turnPictures(delta) }
    }
    Btn {
        x: 824; y: 674; width: 184; height: 64
        enabled: !picker.pictures.busy
        text: "Look again"
        onTapped: picker.app.lookForPictures()
    }
    Label { x: 16; y: 640; width: 992; color: Theme.danger; text: picker.message }
}
