pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var b: v.backups || ({})

    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Backups"
        backText: screen.b.choosing ? "Backups" : "Settings"
        onBack: screen.b.choosing ? screen.app.backupCancelChoose() : screen.app.go("settings")
        navEnabled: !(screen.b.files && screen.b.files.busy)
    }

    Column {
        x: 16
        y: 68
        spacing: 12
        visible: !screen.b.choosing
        Label { font.pixelSize: Theme.fontHeading; font.bold: true; text: "Last good backup: " + (screen.b.lastGood || "") }
        Label {
            visible: !!screen.b.error
            width: 992
            wrapMode: Text.Wrap
            maximumLineCount: 3
            elide: Text.ElideRight
            color: Theme.danger
            font.bold: true
            text: "Last error: " + (screen.b.error || "")
        }
        Label {
            width: 992
            wrapMode: Text.WrapAnywhere
            maximumLineCount: 3
            elide: Text.ElideRight
            text: screen.b.folder ? "Copies go to " + screen.b.folder : "No folder is chosen. Plug in a USB stick and choose a folder on it."
        }
        Row {
            spacing: 8
            Btn { width: 272; height: 72; primary: !screen.b.folder; text: screen.b.folder ? "Change folder" : "Choose folder"; onTapped: screen.app.backupChoose() }
            Btn { width: 272; height: 72; text: screen.b.busy ? "Backing up..." : "Back up now"; enabled: !!screen.b.folder && !screen.b.busy; reason: screen.b.folder ? "" : "Choose a folder first"; onTapped: screen.app.backupNow() }
        }
        Label {
            width: 700
            wrapMode: Text.WordWrap
            color: Theme.textMuted
            text: "While the till is on, a checked and encrypted copy is saved every " + screen.b.minutes + " minutes. The newest " + screen.b.newest + " are kept, and the last copy of each of " + screen.b.days + " days.\n\nThe key is not copied. A copy opens only with this till's key file or the recovery key."
        }
    }

    FolderList {
        x: 16
        y: 64
        visible: !!screen.b.choosing
        f: screen.b.files || ({})
        onUp: screen.app.backupUp()
        onRoot: path => screen.app.backupBrowse(path)
        onPicked: path => screen.app.backupBrowse(path)
        onTurned: delta => screen.app.backupFolderTurn(delta)
    }
    Column {
        x: 640
        y: 64
        spacing: 16
        visible: !!screen.b.choosing
        Label { width: 360; wrapMode: Text.WordWrap; text: "Choose where the copies go, best on a USB stick. The till makes a folder of its own there." }
        Btn { width: 360; height: 72; primary: true; text: (screen.b.files || {}).busy ? "Checking folder..." : "Use this folder"; enabled: !(screen.b.files || {}).busy; onTapped: screen.app.backupUseHere() }
        Btn { width: 360; height: 64; text: "Look again"; enabled: !(screen.b.files || {}).busy; onTapped: screen.app.backupRefreshChooser() }
        Btn { width: 360; height: 64; text: "Cancel"; onTapped: screen.app.backupCancelChoose() }
        Label { width: 360; wrapMode: Text.Wrap; maximumLineCount: 6; elide: Text.ElideRight; color: Theme.danger; font.bold: true; text: (screen.b.files || {}).error || "" }
    }

    Label { x: 16; y: 724; width: 992; elide: Text.ElideRight; color: screen.v.messageGood ? Theme.primary : Theme.danger; font.bold: true; visible: !screen.b.choosing && !(screen.v.messageGood && !!screen.b.error); text: screen.v.message }
}
