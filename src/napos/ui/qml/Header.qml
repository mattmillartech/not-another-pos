import QtQuick

Rectangle {
    required property var app
    id: header
    property string title: ""
    property bool admin: false
    // An admin section: Back at the left, Exit admin at the right, and nothing else.
    property bool section: false
    property string backText: ""  // where Back leads; empty for no Back
    property bool exitShown: true
    property bool navEnabled: true  // off while a file is read or written
    signal back()
    // Where the demo note and the backup warning may stand.
    property real bannerLeft: section ? 544 : 200
    property real bannerRight: section ? 848 : width - 16
    property real bannerCenter: section ? (bannerLeft + bannerRight) / 2 : width / 2
    // A passcode, keyboard or cash drawer panel has its own Cancel.
    readonly property bool covered: !!(app.view.lock.title || app.view.naming.title || app.view.drawer.kind)
    width: 1024
    height: 56
    color: admin ? Theme.adminHeader : Theme.selected
    Label {
        visible: !header.section
        x: 16
        width: Math.max(0, banner.x - 32)
        anchors.verticalCenter: parent.verticalCenter
        color: Theme.textOnDark
        font.pixelSize: Theme.fontTitle
        fontSizeMode: Text.HorizontalFit
        minimumPixelSize: 16
        font.bold: true
        text: header.title
    }
    Btn {
        x: 8; y: 4; width: 176; height: 48
        size: Theme.fontMd
        visible: header.section && header.backText !== "" && !header.covered
        enabled: header.navEnabled
        text: "\u2039 " + header.backText
        onTapped: header.back()
    }
    Column {
        visible: header.section
        x: 196
        width: 340
        anchors.verticalCenter: parent.verticalCenter
        Label {
            visible: header.title !== ""
            width: parent.width
            color: Theme.textOnDark
            font.pixelSize: Theme.fontBodySm
            text: "ADMIN"
        }
        Label {
            width: parent.width
            color: Theme.textOnDark
            font.pixelSize: Theme.fontTitle
            fontSizeMode: Text.HorizontalFit
            minimumPixelSize: Theme.fontMd
            font.bold: true
            text: header.title || "ADMIN"
        }
    }
    Column {
        id: banner
        readonly property real maxWidth: Math.max(0, header.bannerRight - header.bannerLeft)
        readonly property string warning: header.app.view.backupWarning
        width: Math.min(Math.max(note.implicitWidth, warning ? warningText.implicitWidth + 20 : 0), maxWidth)
        x: Math.max(header.bannerLeft, Math.min(Math.round(header.bannerCenter - width / 2), header.bannerRight - width))
        anchors.verticalCenter: parent.verticalCenter
        spacing: 2
        Label {
            id: note
            visible: text !== ""
            width: banner.width
            horizontalAlignment: Text.AlignHCenter
            fontSizeMode: Text.HorizontalFit
            minimumPixelSize: Theme.fontSm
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
                width: Math.min(implicitWidth, parent.width - 8)
                font.pixelSize: Theme.fontMd
                font.bold: true
                color: Theme.textOnDark
                text: banner.warning
            }
        }
    }
    Btn {
        x: 864; y: 4; width: 152; height: 48
        size: Theme.fontMd
        visible: header.section && header.exitShown && !header.covered
        enabled: header.navEnabled
        text: "Exit admin"
        onTapped: header.app.go("sell")
    }
}
