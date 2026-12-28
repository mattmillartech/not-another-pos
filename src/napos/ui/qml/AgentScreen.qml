import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var a: v.agent
    property var proposal: a.item || ({})
    property var diffLines: proposal.details || []
    property int diffPageSize: 4
    property int diffPage: 0
    property int diffPages: Math.max(1, Math.ceil(diffLines.length / diffPageSize))
    readonly property int clampedDiffPage: Math.max(0, Math.min(diffPage, diffPages - 1))
    readonly property string diffKey: (proposal.id || "") + "\n" + diffLines.join("\n")
    onDiffKeyChanged: diffPage = 0
    component PicturePreview: Column {
        property string caption
        property url picture
        spacing: 4
        Label { text: parent.caption }
        Rectangle {
            width: 224; height: 186; color: "#eef1f4"; radius: 4
            Image {
                id: preview
                anchors.fill: parent
                fillMode: Image.PreserveAspectFit
                source: parent.parent.picture
            }
            Label { anchors.centerIn: parent; text: "No picture"; visible: preview.source.toString() === "" }
        }
    }

    Header { app: screen.app; title: "ADMIN  ·  Agent proposals"; admin: true }
    Btn { x: 836; y: 4; width: 180; height: 48; text: "Back to products"; onTapped: screen.app.go("admin") }

    Row {
        x: 16; y: 72; spacing: 12
        Btn {
            width: 208; selected: !!a.enabled
            text: a.enabled ? "Agent access: on" : "Agent access: off"
            onTapped: screen.app.toggleAgent()
        }
        Btn {
            width: 250; enabled: !!a.enabled && a.missing > 0
            text: "Ask for pictures (" + (a.missing || 0) + ")"
            onTapped: screen.app.askAgentPictures()
        }
        Btn {
            width: 240; enabled: !!a.enabled && a.pictures > 0
            text: "Approve all pictures"
            onTapped: screen.app.approveAgentPictures()
        }
    }

    Label {
        x: 16; y: 144; width: 992
        text: a.enabled ? (a.count || 0) + " pending" + (a.request ? "  ·  Picture request open" : "")
                        : "Turn on agent access to share the catalogue and receive proposals."
    }

    Rectangle {
        x: 16; y: 180; width: 992; height: 444; radius: 8
        color: "white"; border.color: "#d5dbe1"
        visible: !!proposal.id
        Label { x: 16; y: 12; width: 960; font.bold: true; text: proposal.kind || "" }
        Label { x: 16; y: 40; width: 960; font.pixelSize: 26; font.bold: true; text: proposal.name || "" }
        Row {
            x: 16; y: 82; spacing: 24; visible: !!proposal.picture
            PicturePreview { caption: "Current picture"; picture: proposal.current || "" }
            PicturePreview { caption: "Proposed picture"; picture: proposal.proposed || "" }
        }
        Item {
            id: differences
            x: 16; y: 86; width: 960; height: screen.diffPages > 1 ? 150 : 210
            clip: true
            visible: !proposal.picture
            Column {
                id: details
                spacing: 8
                Repeater {
                    model: screen.diffLines.slice(
                        screen.clampedDiffPage * screen.diffPageSize,
                        (screen.clampedDiffPage + 1) * screen.diffPageSize
                    )
                    Label { width: differences.width; wrapMode: Text.Wrap; text: modelData }
                }
            }
        }
        Pager {
            id: diffPager
            x: 16; y: 244; buttonWidth: 160; labelWidth: 136; barHeight: 48
            prevText: "Earlier fields"; nextText: "More fields"
            page: screen.clampedDiffPage; pages: screen.diffPages
            visible: !proposal.picture && screen.diffPages > 1
            onTurned: function(delta) {
                screen.diffPage = Math.max(0, Math.min(screen.clampedDiffPage + delta, screen.diffPages - 1))
            }
        }
        Label {
            x: 16; y: 304; width: 960; maximumLineCount: 2; wrapMode: Text.Wrap
            text: proposal.note ? "Agent note: " + proposal.note : ""
        }
        Label {
            x: 16; y: 358; width: 960; maximumLineCount: 2; wrapMode: Text.Wrap
            color: "#a3261b"; text: proposal.problem || ""
        }
    }

    Label {
        x: 16; y: 204; visible: !!a.enabled && !proposal.id
        text: "No proposals to review."
    }
    Label {
        x: 16; y: 634; width: 992; maximumLineCount: 2; wrapMode: Text.Wrap
        color: v.messageGood && !v.agentError ? "#14633f" : "#a3261b"
        text: v.message || v.agentError
    }
    Pager {
        x: 16; y: 696; buttonWidth: 128; labelWidth: 120; barHeight: 56
        page: a.page || 0; pages: a.count || 1; visible: !!proposal.id
        onTurned: function(delta) { screen.app.turnAgent(delta) }
    }
    Row {
        x: 632; y: 696; spacing: 12; visible: !!proposal.id
        Btn {
            property string pressedTicket
            width: 182; text: "Reject"; danger: true
            onPressed: pressedTicket = proposal.ticket || ""
            onTapped: screen.app.reviewAgentProposal(pressedTicket, false)
        }
        Btn {
            property string pressedTicket
            width: 182; text: "Approve"; primary: true; enabled: !proposal.problem
            onPressed: pressedTicket = proposal.ticket || ""
            onTapped: screen.app.reviewAgentProposal(pressedTicket, true)
        }
    }
}
