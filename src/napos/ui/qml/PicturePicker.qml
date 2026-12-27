pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: picker
    required property var app
    property var pictures
    property string productName
    property string message

    Rectangle { anchors.fill: parent; color: "#eef1f4" }
    MouseArea { anchors.fill: parent } // keep taps on the picker until Back or a choice

    Header { app: picker.app; title: "ADMIN  ·  Product picture"; admin: true; bannerRight: 840 }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back"; onTapped: picker.app.closePictures() }
    Label {
        x: 16; y: 72; width: 990
        text: "Choose a picture for " + picker.productName
        elide: Text.ElideRight
        font.pixelSize: 24
    }
    Grid {
        x: 16; y: 120; columns: 4; spacing: 8
        Repeater {
            model: picker.visible ? picker.pictures.choices : []
            Rectangle {
                id: choice
                required property var modelData
                width: 242; height: 166; radius: 8
                color: area.pressed ? "#d5dbe1" : "white"
                border.color: "#8b949e"
                Image {
                    x: 8; y: 8; width: 226; height: 120
                    source: choice.modelData.source
                    fillMode: Image.PreserveAspectFit
                }
                Text {
                    x: 8; y: 134; width: 226
                    textFormat: Text.PlainText
                    font.pixelSize: 16
                    elide: Text.ElideRight
                    horizontalAlignment: Text.AlignHCenter
                    text: choice.modelData.name
                }
                MouseArea { id: area; anchors.fill: parent; onClicked: picker.app.choosePicture(choice.modelData.index) }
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
    Label { x: 16; y: 640; width: 992; color: "#a3261b"; text: picker.message }
}
