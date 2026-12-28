import QtQuick

// Which days, what each row is and which columns, with the layouts the owner has saved.
Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var r: v.reports || ({})
    property var cal: r.calendar || ({})
    property bool pickingDate: !!cal.which
    // As many buttons as there are fit left of the saved layouts.
    property int groupWidth: Math.min(113, Math.floor(600 / Math.max((r.groups || []).length, 1)) - 8)

    Label { x: 8; y: 174; font.bold: true; text: "Which days" }
    Grid {
        x: 8; y: 198; columns: 4; spacing: 6
        Repeater {
            model: screen.r.periods || []
            Btn { width: 144; height: 48; size: 17; selected: modelData.on; text: modelData.name; onTapped: screen.app.reportPeriod(modelData.key) }
        }
    }
    Label { x: 8; y: 306; width: 600; height: 36; visible: !screen.pickingDate; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap; text: screen.r.when || "" }
    Row {
        x: 8; y: 346; spacing: 8
        visible: !!screen.r.closes
        Btn { width: 296; height: 52; text: "<  Day closed before"; enabled: !!screen.r.canBack; onTapped: screen.app.reportBack(1) }
        Btn { width: 296; height: 52; text: "Later  >"; enabled: !!screen.r.canForward; onTapped: screen.app.reportBack(-1) }
    }
    Row {
        x: 8; y: 346; spacing: 8
        visible: !!screen.r.dates && !screen.pickingDate
        Btn { width: 296; height: 58; size: 17; text: "From\n" + (screen.r.first || ""); onTapped: screen.app.reportOpenCalendar("first") }
        Btn { width: 296; height: 58; size: 17; text: "To\n" + (screen.r.last || ""); onTapped: screen.app.reportOpenCalendar("last") }
    }

    // ----- inline calendar grid -----
    Item {
        x: 8; y: 306; width: 600; height: 454
        visible: screen.pickingDate
        Row {
            spacing: 8
            Btn { width: 246; height: 48; size: 16; selected: screen.cal.which === "first"; text: "From: " + (screen.r.first || ""); onTapped: screen.app.reportOpenCalendar("first") }
            Btn { width: 246; height: 48; size: 16; selected: screen.cal.which === "last"; text: "To: " + (screen.r.last || ""); onTapped: screen.app.reportOpenCalendar("last") }
            Btn { width: 92; height: 48; size: 16; text: "Close"; onTapped: screen.app.reportCloseCalendar() }
        }
        Row {
            y: 54; spacing: 8
            Btn { width: 116; height: 48; size: 16; enabled: !!screen.cal.canPrev; text: "< month"; onTapped: screen.app.reportCalendarMonth(-1) }
            Label { width: 228; height: 48; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; font.bold: true; font.pixelSize: 19; text: screen.cal.monthLabel || "" }
            Btn { width: 116; height: 48; size: 16; text: "Today"; onTapped: screen.app.reportPickToday() }
            Btn { width: 116; height: 48; size: 16; enabled: !!screen.cal.canNext; text: "month >"; onTapped: screen.app.reportCalendarMonth(1) }
        }
        Row {
            y: 106; spacing: 4
            Repeater {
                model: screen.cal.weekdays || []
                Label { width: 82; height: 20; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; font.bold: true; font.pixelSize: 14; color: "#4a545e"; text: modelData }
            }
        }
        Grid {
            y: 130; columns: 7; spacing: 4
            Repeater {
                model: screen.cal.cells || []
                Item {
                    width: 82; height: 48
                    Btn {
                        anchors.fill: parent
                        visible: modelData.day > 0
                        size: 18
                        text: modelData.day > 0 ? String(modelData.day) : ""
                        enabled: !!modelData.enabled
                        selected: !!modelData.selected
                        onTapped: screen.app.reportPickDate(modelData.iso)
                    }
                }
            }
        }
    }

    Label { x: 8; y: 416; visible: !screen.pickingDate && (screen.r.groups || []).length > 1; font.bold: true; text: "One row for each" }
    Row {
        x: 8; y: 440; spacing: 8
        visible: !screen.pickingDate && (screen.r.groups || []).length > 1
        Repeater {
            model: screen.r.groups || []
            Btn { width: screen.groupWidth; height: 52; size: 17; selected: modelData.on; text: modelData.name; onTapped: screen.app.reportGroup(modelData.key) }
        }
    }
    Label { x: 8; y: 504; visible: !screen.pickingDate && screen.r.report === "sales"; font.bold: true; text: "Columns" }
    Row {
        x: 8; y: 528; spacing: 8
        visible: !screen.pickingDate
        Repeater {
            model: screen.r.columns || []
            Btn { width: screen.r.byMethod ? 113 : 78; height: 52; size: 15; selected: modelData.on; text: modelData.name; onTapped: screen.app.reportColumn(modelData.key) }
        }
    }
    Label {
        x: 8; y: 590; width: 600; wrapMode: Text.WordWrap; font.pixelSize: 16; color: "#4a545e"
        visible: !screen.pickingDate && !!screen.r.byMethod && !warning.text
        text: "The same amounts as in Close day. A sale paid two ways has no discount or tax of its own for each, so there are no such columns."
    }
    Label {
        id: warning
        x: 8; y: 590; width: 600; height: 52; wrapMode: Text.WordWrap; verticalAlignment: Text.AlignVCenter; font.bold: true; color: "#a3261b"
        visible: !screen.pickingDate
        text: screen.v.message || screen.r.unfinished || ""
    }
    // Only as wide as Previous and the page number of the report, which do nothing at first: a double tap is safe.
    Btn { x: 8; y: 696; width: 320; height: 64; visible: !screen.pickingDate; primary: true; size: 22; text: "Show report"; onTapped: screen.app.reportShow() }

    // ----- saved layouts -----
    Label { x: 624; y: 174; font.bold: true; text: "Saved layouts" }
    Label {
        x: 624; y: 204; width: 392; wrapMode: Text.WordWrap; color: "#4a545e"
        visible: (screen.r.layouts || []).length === 0
        text: "None yet. Save what is chosen here under a name, to have it again in one tap."
    }
    Column {
        x: 624; y: 198; spacing: 6
        Repeater {
            model: screen.r.layouts || []
            Btn { width: 392; height: 48; selected: modelData.on; text: modelData.name; onTapped: screen.app.reportPick(modelData.id) }
        }
    }
    Pager {
        x: 624; y: 472; barHeight: 48; buttonWidth: 120; labelWidth: 136
        visible: (screen.r.layoutPages || 1) > 1
        page: screen.r.layoutPage || 0
        pages: screen.r.layoutPages || 1
        onTurned: function(delta) { screen.app.reportTurn(delta) }
    }
    Btn { x: 624; y: 540; width: 392; height: 64; visible: !screen.r.removing; enabled: !!screen.r.changed; text: screen.r.changed ? "Save changes to " + screen.r.layout : "Save changes"; onTapped: screen.app.reportSaveChanges() }
    Btn { x: 624; y: 616; width: 392; height: 64; visible: !screen.r.removing; text: "Save as a new layout"; onTapped: screen.app.reportSaveAs() }
    Btn { x: 624; y: 696; width: 392; height: 64; visible: !screen.r.removing; enabled: !!screen.r.layout; text: "Delete this layout"; onTapped: screen.app.reportRemove() }
    Btn { x: 624; y: 540; width: 392; height: 64; visible: !!screen.r.removing; danger: true; text: "Delete " + (screen.r.layout || ""); onTapped: screen.app.reportConfirmRemove() }
    Btn { x: 624; y: 696; width: 392; height: 64; visible: !!screen.r.removing; text: "Keep it"; onTapped: screen.app.reportKeep() }
}
