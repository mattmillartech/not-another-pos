import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var a: v.agent
    property var proposal: a.item || ({})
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

    Header { app: screen.app; title: "ADMIN  \u00b7  Agent proposals"; admin: true; adminNav: true }
    AdminNavBar { app: screen.app; active: "agent" }

    Row {
        x: 16; y: 120; spacing: 12
        Btn {
            width: 208; height: 52; selected: !!a.enabled
            text: a.enabled ? "Agent access: on" : "Agent access: off"
            onTapped: screen.app.toggleAgent()
        }
        Btn {
            width: 250; height: 52; enabled: !!a.enabled && a.missing > 0
            text: "Ask for pictures (" + (a.missing || 0) + ")"
            onTapped: screen.app.askAgentPictures()
        }
        Btn {
            width: 240; height: 52; enabled: !!a.enabled && a.pictures > 0
            text: "Approve all pictures"
            onTapped: screen.app.approveAgentPictures()
        }
    }

    Label {
        x: 16; y: 180; width: 992
        text: a.enabled ? (a.count || 0) + " pending" + (a.request ? "  \u00b7  Picture request open" : "")
                        : "Turn on agent access to share the catalogue and receive proposals."
    }

    Rectangle {
        x: 16; y: 212; width: 992; height: 416; radius: 8
        color: "white"; border.color: "#d5dbe1"
        visible: !!proposal.id
        Label { x: 16; y: 10; width: 960; font.bold: true; text: proposal.kind || "" }
        Label { x: 16; y: 36; width: 960; font.pixelSize: 26; font.bold: true; text: proposal.name || "" }
        Row {
            x: 16; y: 74; spacing: 24; visible: !!proposal.picture
            PicturePreview { caption: "Current picture"; picture: proposal.current || "" }
            PicturePreview { caption: "Proposed picture"; picture: proposal.proposed || "" }
        }
        Flickable {
            id: differences
            x: 16; y: 78; width: 960; height: 176
            clip: true
            visible: !proposal.picture
            contentWidth: width
            contentHeight: details.height
            boundsBehavior: Flickable.StopAtBounds
            onVisibleChanged: contentY = 0
            Column {
                id: details
                spacing: 8
                Repeater {
                    model: proposal.details || []
                    onModelChanged: differences.contentY = 0
                    Label { width: differences.width; wrapMode: Text.Wrap; text: modelData }
                }
            }
        }
        Label {
            x: 16; y: 260; width: 960
            text: "Swipe to read the full change"
            visible: differences.visible && differences.contentHeight > differences.height
        }
        Label {
            x: 16; y: 288; width: 960; maximumLineCount: 2; wrapMode: Text.Wrap
            text: proposal.note ? "Agent note: " + proposal.note : ""
        }
        Label {
            x: 16; y: 342; width: 960; maximumLineCount: 2; wrapMode: Text.Wrap
            color: "#a3261b"; text: proposal.problem || ""
        }
    }

    Label {
        x: 16; y: 224; visible: !!a.enabled && !proposal.id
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
