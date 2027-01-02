pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property Controller app
    property var s: screen.app.status
    property var a: screen.app.agent.view
    property var proposal: a.item || ({})
    property var diffLines: proposal.details || []
    property int diffPageSize: 4
    property int diffPage: 0
    property int diffPages: Math.max(1, Math.ceil(diffLines.length / diffPageSize))
    readonly property int clampedDiffPage: Math.max(0, Math.min(diffPage, diffPages - 1))
    readonly property string diffKey: (proposal.id || "") + "\n" + diffLines.join("\n")
    onDiffKeyChanged: diffPage = 0
    property bool batchPreview: false
    property int batchPage: 0
    readonly property int perPage: 6
    readonly property int batchPages: Math.max(1, Math.ceil((a.validPictures || 0) / perPage))
    // The batch can shrink under the page on screen.
    readonly property int shownPage: Math.min(batchPage, batchPages - 1)
    onShowingBatchChanged: batchPage = 0
    readonly property bool showingBatch: batchPreview && !!a.enabled && (a.validPictures || 0) > 0

    Connections {
        target: screen.app.agent
        function onChanged() {
            if (!screen.a.enabled || (screen.a.validPictures || 0) === 0) {
                screen.batchPreview = false
            }
        }
    }
    component PicturePreview: Column {
        id: previewBox
        property string caption
        property url picture
        spacing: 4
        Label { text: previewBox.caption }
        Rectangle {
            width: 224; height: 176; color: Theme.canvasBg; radius: Theme.radiusSm
            Image {
                id: preview
                anchors.fill: parent
                fillMode: Image.PreserveAspectFit
                source: previewBox.picture
            }
            Label { anchors.centerIn: parent; text: "No picture"; visible: preview.source.toString() === "" }
        }
    }

    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Review changes"
        backText: "Admin"
        onBack: screen.app.go("admin_home")
    }

    Row {
        x: 16; y: 64; spacing: 10
        Btn {
            width: 196; height: 48; size: Theme.fontMd; selected: !!screen.a.enabled
            text: screen.a.enabled ? "Agent access: on" : "Agent access: off"
            onTapped: screen.app.agent.toggleAgent()
        }
        Btn {
            width: 236; height: 48; size: Theme.fontMd; enabled: !!screen.a.enabled && (screen.a.missing || 0) > 0
            text: "Ask for pictures (" + (screen.a.missing || 0) + ")"
            onTapped: screen.app.agent.askAgentPictures()
        }
        Btn {
            width: 168; height: 48; size: Theme.fontMd; enabled: !!screen.a.enabled && !!screen.a.request
            text: "Cancel request"
            onTapped: screen.app.agent.cancelAgentRequest()
        }
        Btn {
            width: 264; height: 48; size: Theme.fontMd; enabled: !!screen.a.enabled && (screen.a.validPictures || 0) > 0
            selected: screen.showingBatch
            text: "Review picture batch (" + (screen.a.validPictures || 0) + ")"
            onTapped: screen.batchPreview = !screen.showingBatch
        }
    }

    Row {
        x: 16; y: 120; spacing: 8
        Btn {
            objectName: "reviewFilterAll"
            width: 124; height: 48; size: Theme.fontMd
            selected: (screen.a.sourceFilter || "all") === "all"
            text: "All (" + (screen.a.totalCount || 0) + ")"
            onTapped: screen.app.agent.setSourceFilter("all")
        }
        Btn {
            objectName: "reviewFilterWeb"
            width: 172; height: 48; size: Theme.fontMd
            selected: screen.a.sourceFilter === "web_admin"
            text: "Web admin (" + (screen.a.webCount || 0) + ")"
            onTapped: screen.app.agent.setSourceFilter("web_admin")
        }
        Btn {
            objectName: "reviewFilterAgent"
            width: 172; height: 48; size: Theme.fontMd
            selected: screen.a.sourceFilter === "agent"
            text: "MCP agent (" + (screen.a.agentCount || 0) + ")"
            onTapped: screen.app.agent.setSourceFilter("agent")
        }
    }

    Label {
        x: 508; y: 120; width: 500; height: 48
        verticalAlignment: Text.AlignVCenter
        horizontalAlignment: Text.AlignRight
        font.pixelSize: Theme.fontMd
        color: Theme.textMuted
        elide: Text.ElideRight
        text: (screen.a.count || 0) + " pending shown"
            + (screen.a.request
                ? "  ·  Picture request (" + (screen.a.requestedCount || 0) + ")"
                : "")
    }

    Rectangle {
        x: 16; y: 176; width: 992; height: 426; radius: Theme.radiusMd
        color: Theme.surface; border.color: Theme.surfacePressed
        visible: !screen.proposal.id && !screen.showingBatch
        Column {
            x: 24; y: 20; width: 944; spacing: 14
            Label {
                width: 944; font.pixelSize: Theme.fontTitle; font.bold: true
                text: (screen.a.totalCount || 0) > 0
                    ? "No pending changes match this filter."
                    : (screen.a.enabled ? "No pending changes to review." : "No pending changes to review.")
            }
            Label {
                width: 944; font.pixelSize: Theme.fontMd; color: Theme.textMuted; wrapMode: Text.WordWrap
                text: (screen.a.totalCount || 0) > 0
                    ? "Switch the source filter above to review pending changes from other sources."
                    : (screen.a.enabled
                        ? "Waiting for proposals from Web administration or your MCP client. Point MCP clients at the exchange folder below."
                        : "Pending changes submitted from Web administration appear here automatically. Turn on agent access above to also receive MCP client proposals.")
            }
            Rectangle {
                width: 944; height: folderCol.implicitHeight + 24; radius: Theme.radiusMd
                color: Theme.surfaceMuted; border.color: Theme.surfacePressed
                Column {
                    id: folderCol
                    x: 16; y: 12; width: 912; spacing: 4
                    Label { font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textMuted; text: "Exchange folder" }
                    Label {
                        width: 912; font.pixelSize: Theme.fontMd; wrapMode: Text.WrapAnywhere; maximumLineCount: 2
                        text: screen.a.exchangeFolder || ""
                    }
                }
            }
            Rectangle {
                width: 944; height: cmdCol.implicitHeight + 24; radius: Theme.radiusMd
                color: Theme.surfaceMuted; border.color: Theme.surfacePressed
                Column {
                    id: cmdCol
                    x: 16; y: 12; width: 912; spacing: 4
                    Label { font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textMuted; text: "MCP server command" }
                    Label {
                        width: 912; font.pixelSize: Theme.fontMd; wrapMode: Text.WrapAnywhere; maximumLineCount: 2
                        text: "napos-mcp --dir " + (screen.a.exchangeFolder || "")
                    }
                }
            }
            Label {
                width: 944; font.pixelSize: Theme.fontMd; color: Theme.textMuted; wrapMode: Text.WordWrap
                text: "The till does not call AI services. Every proposal stays local until an administrator approves it with a passcode."
            }
        }
    }

    Rectangle {
        x: 16; y: 176; width: 992; height: 426; radius: Theme.radiusMd
        color: Theme.surface; border.color: Theme.surfacePressed
        visible: !!screen.proposal.id && !screen.showingBatch
        Row {
            x: 16; y: 12; spacing: 10
            Rectangle {
                objectName: "reviewSourceBadge"
                height: 28
                width: sourceBadgeLabel.implicitWidth + 18
                radius: 14
                color: screen.proposal.source === "web_admin" ? Theme.selected : Theme.surfaceMuted
                border.width: screen.proposal.source === "web_admin" ? 0 : 1
                border.color: Theme.border
                Label {
                    id: sourceBadgeLabel
                    anchors.centerIn: parent
                    font.pixelSize: Theme.fontXs
                    font.bold: true
                    color: screen.proposal.source === "web_admin" ? Theme.textOnDark : Theme.textPrimary
                    text: screen.proposal.sourceLabel || "MCP agent"
                }
            }
            Rectangle {
                objectName: "reviewStatusBadge"
                height: 28
                width: statusBadgeLabel.implicitWidth + 18
                radius: 14
                color: Theme.warningSurface
                border.width: 1
                border.color: Theme.warningBorder
                Label {
                    id: statusBadgeLabel
                    anchors.centerIn: parent
                    font.pixelSize: Theme.fontXs
                    font.bold: true
                    color: Theme.warningText
                    text: screen.proposal.status || "Pending review"
                }
            }
            Label {
                height: 28
                verticalAlignment: Text.AlignVCenter
                font.pixelSize: Theme.fontMd
                font.bold: true
                color: Theme.textPrimary
                text: screen.proposal.kind || ""
            }
            Label {
                objectName: "reviewSubmitterMeta"
                height: 28
                verticalAlignment: Text.AlignVCenter
                font.pixelSize: Theme.fontSm
                color: Theme.textMuted
                text: (screen.proposal.submittedBy ? "By " + screen.proposal.submittedBy : "")
                    + (screen.proposal.submittedAt ? "  ·  " + screen.proposal.submittedAt : "")
            }
        }
        Label { x: 16; y: 46; width: 960; font.pixelSize: Theme.fontHeading; font.bold: true; text: screen.proposal.name || "" }
        Row {
            x: 16; y: 86; spacing: 24; visible: !!screen.proposal.picture
            PicturePreview { caption: "Current picture"; picture: screen.proposal.current || "" }
            PicturePreview { caption: "Proposed picture"; picture: screen.proposal.proposed || "" }
        }
        Item {
            id: differences
            x: 16; y: 88; width: 960; height: screen.diffPages > 1 ? 150 : 204
            clip: true
            visible: !screen.proposal.picture
            Column {
                id: details
                spacing: 8
                Repeater {
                    model: screen.diffLines.slice(
                        screen.clampedDiffPage * screen.diffPageSize,
                        (screen.clampedDiffPage + 1) * screen.diffPageSize
                    )
                    Label {
                        required property string modelData
                        width: differences.width; wrapMode: Text.Wrap; text: modelData
                    }
                }
            }
        }
        Pager {
            id: diffPager
            x: 16; y: 244; buttonWidth: 160; labelWidth: 136; barHeight: 48
            prevText: "Earlier fields"; nextText: "More fields"
            page: screen.clampedDiffPage; pages: screen.diffPages
            visible: !screen.proposal.picture && screen.diffPages > 1
            onTurned: function(delta) {
                screen.diffPage = Math.max(0, Math.min(screen.clampedDiffPage + delta, screen.diffPages - 1))
            }
        }
        Label {
            x: 16; y: 302; width: 960; maximumLineCount: 2; wrapMode: Text.Wrap
            text: screen.proposal.note ? "Note: " + screen.proposal.note : ""
        }
        Label {
            x: 16; y: 356; width: 960; maximumLineCount: 2; wrapMode: Text.Wrap
            color: Theme.danger; text: screen.proposal.problem || ""
        }
    }

    Rectangle {
        x: 16; y: 176; width: 992; height: 426; radius: Theme.radiusMd
        color: Theme.surface; border.color: Theme.surfacePressed
        visible: screen.showingBatch
        Item {
            x: 20; y: 10; width: 952; height: 48
            Label {
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                font.pixelSize: Theme.fontLg; font.bold: true
                text: "Picture batch preview (" + (screen.a.validPictures || 0) + " ready)"
            }
            Btn {
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: 196; height: 48; size: 16
                text: "Back to single view"
                onTapped: screen.batchPreview = false
            }
        }
        Rectangle { x: 20; y: 64; width: 952; height: 1; color: Theme.divider }
        Item {
            id: batchList
            x: 20; y: 74; width: 952; height: 334
            Grid {
                id: batchGrid
                width: batchList.width
                columns: 2
                columnSpacing: 16
                rowSpacing: 12
                Repeater {
                    model: (screen.a.pictureBatch || []).slice(screen.shownPage * screen.perPage, (screen.shownPage + 1) * screen.perPage)
                    Rectangle {
                        id: card
                        required property var modelData
                        width: Math.floor((batchGrid.width - batchGrid.columnSpacing) / 2)
                        height: 102
                        radius: Theme.radiusMd
                        color: Theme.surfaceMuted
                        border.color: Theme.surfacePressed
                        Rectangle {
                            x: 11; y: 11; width: 80; height: 80; radius: Theme.radiusMd
                            color: Theme.canvasBg; border.color: Theme.surfacePressed
                            Image {
                                anchors.fill: parent; anchors.margins: 4
                                fillMode: Image.PreserveAspectFit
                                source: card.modelData.proposed || ""
                            }
                        }
                        Column {
                            x: 104; y: 10; width: card.width - 116; spacing: 4
                            Label {
                                width: parent.width; font.pixelSize: Theme.fontMd; font.bold: true
                                maximumLineCount: 2; wrapMode: Text.WordWrap
                                text: card.modelData.name || ""
                            }
                            Label {
                                width: parent.width; font.pixelSize: Theme.fontSm; color: Theme.textMuted
                                maximumLineCount: 2; wrapMode: Text.WordWrap
                                visible: !!(card.modelData.note)
                                text: card.modelData.note ? "Agent note: " + card.modelData.note : ""
                            }
                        }
                    }
                }
            }
        }
    }

    Column {
        x: 16; y: 610; width: 992; spacing: 4
        Label {
            width: 992; font.pixelSize: Theme.fontMd; maximumLineCount: 2; wrapMode: Text.Wrap
            visible: !!(screen.s.message)
            color: screen.s.messageGood ? Theme.primary : Theme.danger
            text: screen.s.message || ""
        }
        Label {
            width: 992; font.pixelSize: Theme.fontMd; maximumLineCount: 2; wrapMode: Text.Wrap
            visible: !!(screen.a.agentError)
            color: Theme.danger
            text: screen.a.agentError || ""
        }
    }

    Pager {
        x: 16; y: 696; buttonWidth: 128; labelWidth: 120; barHeight: 64
        page: screen.a.page || 0; pages: screen.a.count || 1
        visible: !!screen.proposal.id && !screen.showingBatch
        onTurned: function(delta) { screen.app.agent.turnAgent(delta) }
    }
    Row {
        x: 632; y: 696; spacing: 12
        visible: !!screen.proposal.id && !screen.showingBatch
        Btn {
            property string pressedTicket
            width: 182; height: 64; text: "Reject"; danger: true
            onPressed: pressedTicket = screen.proposal.ticket || ""
            onPointerTapped: screen.app.agent.reviewAgentProposal(pressedTicket, false)
            onKeyTapped: screen.app.agent.reviewAgentProposal(screen.proposal.ticket || "", false)
        }
        Btn {
            property string pressedTicket
            width: 182; height: 64; text: "Approve"; primary: true; enabled: !screen.proposal.problem
            onPressed: pressedTicket = screen.proposal.ticket || ""
            onPointerTapped: screen.app.agent.reviewAgentProposal(pressedTicket, true)
            onKeyTapped: screen.app.agent.reviewAgentProposal(screen.proposal.ticket || "", true)
        }
    }

    Pager {
        x: 16; y: 696; buttonWidth: 128; labelWidth: 120; barHeight: 64
        page: screen.shownPage; pages: screen.batchPages
        visible: screen.showingBatch
        onTurned: function(delta) { screen.batchPage = screen.shownPage + delta }
    }
    Row {
        x: 632; y: 696; spacing: 12
        visible: screen.showingBatch
        Btn {
            width: 140; height: 64; text: "Cancel"
            onTapped: screen.batchPreview = false
        }
        Btn {
            width: 224; height: 64; primary: true
            text: (screen.a.validPictures || 0) === 1
                ? "Approve 1 picture"
                : "Approve " + (screen.a.validPictures || 0) + " pictures"
            onTapped: screen.app.agent.approveAgentPictures()
        }
    }
}
