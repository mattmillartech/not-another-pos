import QtQuick

// Which days, what each row is and which columns, with the layouts the owner has saved.
Item {
    id: screen
    property var v: app.view
    property var r: v.reports || ({})

    Label { x: 8; y: 126; font.bold: true; text: "Which days" }
    Grid {
        x: 8; y: 152; columns: 4; spacing: 8
        Repeater {
            model: screen.r.periods || []
            Btn { width: 144; size: 17; selected: modelData.on; text: modelData.name; onTapped: app.reportPeriod(modelData.key) }
        }
    }
    Label { x: 8; y: 276; width: 600; height: 48; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap; text: screen.r.when || "" }
    Row {
        x: 8; y: 328; spacing: 8
        visible: !!screen.r.closes
        Btn { width: 296; text: "<  Day closed before"; enabled: !!screen.r.canBack; onTapped: app.reportBack(1) }
        Btn { width: 296; text: "Later  >"; enabled: !!screen.r.canForward; onTapped: app.reportBack(-1) }
    }
    Column {
        x: 8; y: 328; spacing: 8
        visible: !!screen.r.dates
        Repeater {
            model: [["first", "From", screen.r.first || ""], ["last", "To", screen.r.last || ""]]
            Row {
                id: day
                property string which: modelData[0]
                spacing: 8
                Label { width: 48; height: 56; verticalAlignment: Text.AlignVCenter; font.bold: true; text: modelData[1] }
                Btn { width: 80; size: 16; text: "< month"; onTapped: app.reportStep(day.which, "month", -1) }
                Btn { width: 72; size: 16; text: "< day"; onTapped: app.reportStep(day.which, "day", -1) }
                Label { width: 200; height: 56; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; font.bold: true; text: modelData[2] }
                Btn { width: 72; size: 16; text: "day >"; onTapped: app.reportStep(day.which, "day", 1) }
                Btn { width: 80; size: 16; text: "month >"; onTapped: app.reportStep(day.which, "month", 1) }
            }
        }
    }

    Label { x: 8; y: 456; visible: (screen.r.groups || []).length > 1; font.bold: true; text: "One row for each" }
    Row {
        x: 8; y: 482; spacing: 8
        visible: (screen.r.groups || []).length > 1
        Repeater {
            model: screen.r.groups || []
            Btn { width: 113; size: 17; selected: modelData.on; text: modelData.name; onTapped: app.reportGroup(modelData.key) }
        }
    }
    Label { x: 8; y: 546; visible: screen.r.report === "sales"; font.bold: true; text: "Columns" }
    Row {
        x: 8; y: 572; spacing: 8
        Repeater {
            model: screen.r.columns || []
            Btn { width: screen.r.byMethod ? 113 : 78; size: 15; selected: modelData.on; text: modelData.name; onTapped: app.reportColumn(modelData.key) }
        }
    }
    Label {
        x: 8; y: 636; width: 600; wrapMode: Text.WordWrap; font.pixelSize: 16; color: "#4a545e"
        visible: !!screen.r.byMethod && !warning.text
        text: "The same amounts as in Close day. A sale paid two ways has no discount or tax of its own for each, so there are no such columns."
    }
    Label {
        id: warning
        x: 8; y: 636; width: 600; height: 52; wrapMode: Text.WordWrap; verticalAlignment: Text.AlignVCenter; font.bold: true; color: "#a3261b"
        text: screen.v.message || screen.r.unfinished || ""
    }
    // Only as wide as Previous and the page number of the report, which do nothing at first: a double tap is safe.
    Btn { x: 8; y: 696; width: 320; height: 64; primary: true; size: 22; text: "Show report"; onTapped: app.reportShow() }

    // ----- saved layouts -----
    Label { x: 624; y: 126; font.bold: true; text: "Saved layouts" }
    Label {
        x: 624; y: 160; width: 392; wrapMode: Text.WordWrap; color: "#4a545e"
        visible: (screen.r.layouts || []).length === 0
        text: "None yet. Save what is chosen here under a name, to have it again in one tap."
    }
    Column {
        x: 624; y: 152; spacing: 8
        Repeater {
            model: screen.r.layouts || []
            Btn { width: 392; selected: modelData.on; text: modelData.name; onTapped: app.reportPick(modelData.id) }
        }
    }
    Pager {
        x: 624; y: 476; buttonWidth: 120; labelWidth: 136
        visible: (screen.r.layoutPages || 1) > 1
        page: screen.r.layoutPage || 0
        pages: screen.r.layoutPages || 1
        onTurned: function(delta) { app.reportTurn(delta) }
    }
    Btn { x: 624; y: 552; width: 392; height: 64; visible: !screen.r.removing; enabled: !!screen.r.changed; text: screen.r.changed ? "Save changes to " + screen.r.layout : "Save changes"; onTapped: app.reportSaveChanges() }
    Btn { x: 624; y: 624; width: 392; height: 64; visible: !screen.r.removing; text: "Save as a new layout"; onTapped: app.reportSaveAs() }
    Btn { x: 624; y: 696; width: 392; height: 64; visible: !screen.r.removing; enabled: !!screen.r.layout; text: "Delete this layout"; onTapped: app.reportRemove() }
    Btn { x: 624; y: 552; width: 392; height: 64; visible: !!screen.r.removing; danger: true; text: "Delete " + (screen.r.layout || ""); onTapped: app.reportConfirmRemove() }
    Btn { x: 624; y: 696; width: 392; height: 64; visible: !!screen.r.removing; text: "Keep it"; onTapped: app.reportKeep() }
}
