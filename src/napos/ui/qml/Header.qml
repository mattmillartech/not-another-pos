pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    required property Controller app
    id: header
    property string title: ""
    property string logoSource: ""
    property string clerkName: ""
    property string logoAccessibleName: ""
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
    readonly property var nav: header.app.navigation
    readonly property bool showLogo: !header.section && header.logoSource !== "" && headerLogoImg.status === Image.Ready
    // A passcode, keyboard or cash drawer panel has its own Cancel.
    readonly property bool covered: !!(header.nav.lock.title || header.nav.naming.title || header.nav.drawer.kind)
    // Only where leaving is free: Pay has its own way back, and a fresh day close ends with Done.
    readonly property bool warningTappable: (header.nav.backupWarning || "") !== ""
        && header.navEnabled
        && !header.covered
        && !!header.nav.canBackUp
        && header.nav.screen !== "backups"
        && (header.section ? header.exitShown : ["start", "sell"].indexOf(header.nav.screen) >= 0)
        && !(header.nav.receiptPreview && header.nav.receiptPreview.open)
        && !(header.nav.adminHomeScan && header.nav.adminHomeScan.open)
    width: 1024
    height: 56
    color: admin ? Theme.adminHeader : Theme.selected
    Label {
        objectName: "headerTitleText"
        visible: !header.section && !header.showLogo
        x: 16
        width: Math.max(0, banner.x - 32)
        anchors.verticalCenter: parent.verticalCenter
        color: Theme.textOnDark
        font.pixelSize: Theme.fontTitle
        fontSizeMode: Text.HorizontalFit
        minimumPixelSize: 16
        elide: header.clerkName !== "" ? Text.ElideMiddle : Text.ElideRight
        font.bold: true
        text: header.title
    }
    Row {
        id: brandRow
        objectName: "headerBrandRow"
        visible: header.showLogo
        x: 12
        width: Math.max(0, banner.x - 24)
        height: 44
        anchors.verticalCenter: parent.verticalCenter
        spacing: 8
        Rectangle {
            id: logoFrame
            objectName: "headerBrandLogoFrame"
            readonly property real maxBoxWidth: Math.min(96, Math.floor(brandRow.width * 0.48))
            readonly property real naturalBoxWidth: headerLogoImg.implicitHeight > 0
                ? Math.round(36 * headerLogoImg.implicitWidth / headerLogoImg.implicitHeight) + 8
                : 72
            width: Math.max(44, Math.min(maxBoxWidth, naturalBoxWidth))
            height: 44
            radius: Theme.radiusSm
            color: Theme.surface
            border.width: 1
            border.color: Theme.borderSubtle
            clip: true
            anchors.verticalCenter: parent.verticalCenter
            Accessible.role: Accessible.Graphic
            Accessible.name: (header.logoAccessibleName || "Merchant") + " logo"
            Accessible.ignored: !header.showLogo
            Image {
                id: headerLogoImg
                objectName: "headerBrandLogo"
                anchors.fill: parent
                anchors.margins: 4
                fillMode: Image.PreserveAspectFit
                smooth: true
                source: header.section ? "" : header.logoSource
            }
        }
        Label {
            id: clerkLabel
            objectName: "headerClerkName"
            width: Math.max(0, brandRow.width - logoFrame.width - brandRow.spacing)
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.textOnDark
            font.pixelSize: Theme.fontTitle
            fontSizeMode: Text.HorizontalFit
            minimumPixelSize: 14
            font.bold: true
            text: header.clerkName
            Accessible.role: Accessible.StaticText
            Accessible.name: header.clerkName ? "Clerk " + header.clerkName : ""
            Accessible.ignored: !header.showLogo
        }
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
            visible: header.title !== "" && header.admin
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
        readonly property string warning: header.nav.backupWarning
        width: Math.min(Math.max(note.implicitWidth, warning ? warningRow.implicitWidth + 16 : 0), maxWidth)
        x: Math.max(header.bannerLeft, Math.min(Math.round(header.bannerCenter - width / 2), header.bannerRight - width))
        anchors.verticalCenter: parent.verticalCenter
        spacing: 2
        Label {
            id: note
            width: banner.width
            horizontalAlignment: Text.AlignHCenter
            fontSizeMode: Text.HorizontalFit
            minimumPixelSize: Theme.fontSm
            color: Theme.bannerHighlight
            text: header.nav.banner
        }
        Rectangle {
            visible: banner.warning !== ""
            width: banner.width
            height: warningText.implicitHeight + 6
            radius: Theme.radiusSm
            color: warningArea.down ? Theme.dangerPressed : Theme.danger
            border.width: header.warningTappable ? 1 : 0
            border.color: Theme.dangerBorder
            Row {
                id: warningRow
                anchors.centerIn: parent
                spacing: Theme.spaceXs
                Label {
                    id: warningText
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: Theme.textOnDark
                    width: Math.min(implicitWidth, banner.width - 24)
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: Theme.fontSm
                    text: banner.warning
                }
                Label {
                    visible: header.warningTappable
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: Theme.textOnDark
                    text: "\u203a"
                }
            }
        }
    }
    FocusableCard {
        id: warningArea
        visible: header.warningTappable
        enabled: header.warningTappable
        x: banner.x
        width: banner.width
        height: 48
        anchors.verticalCenter: parent.verticalCenter
        baseColor: "transparent"
        pressedColor: "transparent"
        bordered: false
        focusRingColor: Theme.focusRingOnDark
        accessibleName: banner.warning ? banner.warning + ", open backups" : "Open backups"
        onTapped: header.app.go("backups")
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
