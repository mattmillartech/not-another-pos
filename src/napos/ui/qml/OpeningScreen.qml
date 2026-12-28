import QtQuick

Rectangle {
    color: "#eef1f4"

    Header {
        title: "Not Another POS"
    }

    Label {
        anchors.centerIn: parent
        font.pixelSize: 28
        font.bold: true
        color: "#1f3b57"
        text: "Opening till\u2026"
    }
}
