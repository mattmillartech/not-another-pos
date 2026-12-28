import QtQuick

Rectangle {
    required property var app
    id: header
    property string title: ""
    property bool admin: false
    property bool adminNav: false
    property bool showAdmin: true
    property bool navEnabled: true
    property alias actions: extraActions.data
    property real bannerCenter: width / 2
    property real bannerRight: navRow.visible && navRow.width > 0 ? navRow.x - 8 : width - 16
    width: 1024
    height: 56
    color: admin ? Theme.adminHeader : Theme.selected
    Label {
        x: 16
        width: Math.max(0, banner.x - 32)
        anchors.verticalCenter: parent.verticalCenter
        color: Theme.textOnDark
        font.pixelSize: Theme.fontTitle
        fontSizeMode: Text.HorizontalFit
        minimumPixelSize: 16
        font.bold: true
        text: parent.title
    }
    Column {
        id: banner
        readonly property real maxWidth: Math.max(0, parent.bannerRight - 200)
        readonly property string warning: header.app.view.backupWarning
        width: Math.min(Math.max(note.implicitWidth, warning ? warningText.implicitWidth + 20 : 0), maxWidth)
        x: Math.min(Math.round(parent.bannerCenter - width / 2), parent.bannerRight - width)
        anchors.verticalCenter: parent.verticalCenter
        spacing: 2
        Label {
            id: note
            visible: text !== ""
            width: banner.width
            horizontalAlignment: Text.AlignHCenter
            fontSizeMode: Text.HorizontalFit
            minimumPixelSize: 12
            color: Theme.bannerHighlight
            text: header.app.view.banner
        }
        Rectangle {
            visible: banner.warning !== ""
            width: banner.width
            height: warningText.implicitHeight + 8
            radius: Theme.radiusSm
            color: Theme.danger
            border.color: Theme.textOnDark
            border.width: 2
            Label {
                id: warningText
                anchors.centerIn: parent
                font.pixelSize: Theme.fontMd
                font.bold: true
                color: Theme.textOnDark
                text: banner.warning
            }
        }
    }
    Row {
        id: navRow
        visible: header.adminNav
        anchors.right: parent.right
        anchors.rightMargin: 8
        anchors.verticalCenter: parent.verticalCenter
        spacing: 8
        Btn {
            width: extraActions.children.length > 0 ? 88 : 144
            height: 48
            visible: header.showAdmin
            enabled: header.navEnabled
            text: "Admin"
            onTapped: header.app.go("admin")
        }
        Row {
            id: extraActions
            visible: children.length > 0
            spacing: 8
        }
        Btn {
            width: 168
            height: 48
            enabled: header.navEnabled
            text: "Back to sales"
            onTapped: header.app.go("sell")
        }
    }
}
