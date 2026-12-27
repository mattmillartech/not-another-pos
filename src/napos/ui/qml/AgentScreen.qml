pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var a: screen.v.agent
    property var proposal: screen.a.item || ({})
    component PicturePreview: Column {
        id: picPreview
        property string caption
        property url picture
        spacing: 4
        Label { text: picPreview.caption }
        Rectangle {
            width: 224; height: 186; color: "#eef1f4"; radius: 4
            Image {
                id: preview
                anchors.fill: parent
                fillMode: Image.PreserveAspectFit
                source: picPreview.picture
            }
            Label { anchors.centerIn: parent; text: "No picture"; visible: preview.source.toString() === "" }
        }
    }

    Header { app: screen.app; title: "ADMIN  ·  Agent proposals"; admin: true }
    Btn { x: 836; y: 4; width: 180; height: 48; text: "Back to products"; onTapped: screen.app.go("admin") }

    Row {
        x: 16; y: 72; spacing: 12
        Btn {
            width: 208; selected: !!screen.a.enabled
            text: screen.a.enabled ? "Agent access: on" : "Agent access: off"
            onTapped: screen.app.toggleAgent()
        }
        Btn {
            width: 250; enabled: !!screen.a.enabled && screen.a.missing > 0
            text: "Ask for pictures (" + (screen.a.missing || 0) + ")"
            onTapped: screen.app.askAgentPictures()
        }
        Btn {
            width: 240; enabled: !!screen.a.enabled && screen.a.pictures > 0
            text: "Approve all pictures"
            onTapped: screen.app.approveAgentPictures()
        }
    }

    Label {
        x: 16; y: 144; width: 992
        text: screen.a.enabled ? (screen.a.count || 0) + " pending" + (screen.a.request ? "  ·  Picture request open" : "")
                               : "Turn on agent access to share the catalogue and receive proposals."
    }

    Rectangle {
        x: 16; y: 180; width: 992; height: 444; radius: 8
        color: "white"; border.color: "#d5dbe1"
        visible: !!screen.proposal.id
        Label { x: 16; y: 12; width: 960; font.bold: true; text: screen.proposal.kind || "" }
        Label { x: 16; y: 40; width: 960; font.pixelSize: 26; font.bold: true; text: screen.proposal.name || "" }
        Row {
            x: 16; y: 82; spacing: 24; visible: !!screen.proposal.picture
            PicturePreview { caption: "Current picture"; picture: screen.proposal.current || "" }
            PicturePreview { caption: "Proposed picture"; picture: screen.proposal.proposed || "" }
        }
        Flickable {
            id: differences
            x: 16; y: 86; width: 960; height: 188
            clip: true
            visible: !screen.proposal.picture
            contentWidth: width
            contentHeight: details.height
            boundsBehavior: Flickable.StopAtBounds
            onVisibleChanged: contentY = 0
            Column {
                id: details
                spacing: 8
                Repeater {
                    model: screen.proposal.details || []
                    onModelChanged: differences.contentY = 0
                    Label { required property var modelData; width: differences.width; wrapMode: Text.Wrap; text: modelData }
                }
            }
        }
        Label {
            x: 16; y: 282; width: 960
            text: "Swipe to read the full change"
            visible: differences.visible && differences.contentHeight > differences.height
        }
        Label {
            x: 16; y: 304; width: 960; maximumLineCount: 2; wrapMode: Text.Wrap
            text: screen.proposal.note ? "Agent note: " + screen.proposal.note : ""
        }
        Label {
            x: 16; y: 358; width: 960; maximumLineCount: 2; wrapMode: Text.Wrap
            color: "#a3261b"; text: screen.proposal.problem || ""
        }
    }

    Label {
        x: 16; y: 204; visible: !!screen.a.enabled && !screen.proposal.id
        text: "No proposals to review."
    }
    Label {
        x: 16; y: 634; width: 992; maximumLineCount: 2; wrapMode: Text.Wrap
        color: screen.v.messageGood && !screen.v.agentError ? "#14633f" : "#a3261b"
        text: screen.v.message || screen.v.agentError
    }
    Pager {
        x: 16; y: 696; buttonWidth: 128; labelWidth: 120; barHeight: 56
        page: screen.a.page || 0; pages: screen.a.count || 1; visible: !!screen.proposal.id
        onTurned: function(delta) { screen.app.turnAgent(delta) }
    }
    Row {
        x: 632; y: 696; spacing: 12; visible: !!screen.proposal.id
        Btn {
            property string pressedTicket
            width: 182; text: "Reject"; danger: true
            onPressed: pressedTicket = screen.proposal.ticket || ""
            onTapped: screen.app.reviewAgentProposal(pressedTicket, false)
        }
        Btn {
            property string pressedTicket
            width: 182; text: "Approve"; primary: true; enabled: !screen.proposal.problem
            onPressed: pressedTicket = screen.proposal.ticket || ""
            onTapped: screen.app.reviewAgentProposal(pressedTicket, true)
        }
    }
}
