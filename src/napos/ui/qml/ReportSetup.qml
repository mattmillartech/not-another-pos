pragma ComponentBehavior: Bound
import QtQuick

// Which days, what each row is and which columns, with the layouts the owner has saved.
Item {
    required property Controller app
    id: screen
    property var r: screen.app.reports.view
    property var st: screen.app.status
    property var cal: r.calendar || ({})
    property bool pickingDate: !!cal.which
    // As many buttons as there are fit left of the saved layouts.
    property int groupWidth: Math.min(113, Math.floor(600 / Math.max((r.groups || []).length, 1)) - 8)

    Label { x: 8; y: 126; font.bold: true; text: "Which days" }
    Grid {
        x: 8; y: 152; columns: 4; spacing: 8
        Repeater {
            model: screen.r.periods || []
            Btn { required property var modelData; width: 144; size: 17; selected: modelData.on; text: modelData.name; onTapped: screen.app.reports.reportPeriod(modelData.key) }
        }
    }
    Label { x: 8; y: 276; width: 600; height: 48; visible: !screen.pickingDate; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap; text: screen.r.when || "" }
    Row {
        x: 8; y: 328; spacing: 8
        visible: !!screen.r.closes
        Btn { width: 296; text: "<  Day closed before"; enabled: !!screen.r.canBack; onTapped: screen.app.reports.reportBack(1) }
        Btn { width: 296; text: "Later  >"; enabled: !!screen.r.canForward; onTapped: screen.app.reports.reportBack(-1) }
    }
    Row {
        x: 8; y: 328; spacing: 8
        visible: !!screen.r.dates && !screen.pickingDate
        Btn { width: 296; height: 64; size: 17; text: "From\n" + (screen.r.first || ""); onTapped: screen.app.reports.reportOpenCalendar("first") }
        Btn { width: 296; height: 64; size: 17; text: "To\n" + (screen.r.last || ""); onTapped: screen.app.reports.reportOpenCalendar("last") }
    }

    // ----- inline calendar grid -----
    Item {
        x: 8; y: 276; width: 600; height: 476
        visible: screen.pickingDate
        Row {
            spacing: 8
            Btn { width: 246; height: 52; size: 16; selected: screen.cal.which === "first"; text: "From: " + (screen.r.first || ""); onTapped: screen.app.reports.reportOpenCalendar("first") }
            Btn { width: 246; height: 52; size: 16; selected: screen.cal.which === "last"; text: "To: " + (screen.r.last || ""); onTapped: screen.app.reports.reportOpenCalendar("last") }
            Btn { width: 92; height: 52; size: 16; text: "Close"; onTapped: screen.app.reports.reportCloseCalendar() }
        }
        Row {
            y: 60; spacing: 8
            Btn { width: 116; height: 48; size: 16; enabled: !!screen.cal.canPrev; text: "< month"; onTapped: screen.app.reports.reportCalendarMonth(-1) }
            Label { width: 228; height: 48; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; font.bold: true; font.pixelSize: Theme.fontBody; text: screen.cal.monthLabel || "" }
            Btn { width: 116; height: 48; size: 16; text: "Today"; onTapped: screen.app.reports.reportPickToday() }
            Btn { width: 116; height: 48; size: 16; enabled: !!screen.cal.canNext; text: "month >"; onTapped: screen.app.reports.reportCalendarMonth(1) }
        }
        Row {
            y: 114; spacing: 4
            Repeater {
                model: screen.cal.weekdays || []
                Label { required property var modelData; width: 82; height: 22; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; font.bold: true; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: modelData }
            }
        }
        Grid {
            y: 140; columns: 7; spacing: 4
            Repeater {
                model: screen.cal.cells || []
                Item {
                    id: delegateItem
                    required property var modelData
                    width: 82; height: 52
                    Btn {
                        anchors.fill: parent
                        visible: delegateItem.modelData.day > 0
                        size: 18
                        text: delegateItem.modelData.day > 0 ? String(delegateItem.modelData.day) : ""
                        enabled: !!delegateItem.modelData.enabled
                        selected: !!delegateItem.modelData.selected
                        onTapped: screen.app.reports.reportPickDate(delegateItem.modelData.iso)
                    }
                }
            }
        }
    }

    Label { x: 8; y: 450; visible: !screen.pickingDate && (screen.r.groups || []).length > 1; font.bold: true; text: "One row for each" }
    Row {
        x: 8; y: 474; spacing: 8
        visible: !screen.pickingDate && (screen.r.groups || []).length > 1
        Repeater {
            model: screen.r.groups || []
            Btn { required property var modelData; width: screen.groupWidth; height: 52; size: (screen.r.groups || []).length > 6 ? 15 : 17; selected: modelData.on; text: modelData.name; onTapped: screen.app.reports.reportGroup(modelData.key) }
        }
    }
    Label { x: 8; y: 534; visible: !screen.pickingDate && screen.r.report === "sales"; font.bold: true; text: "Columns" }
    Grid {
        x: 8; y: 556; columns: 5; spacing: 8
        visible: !screen.pickingDate
        Repeater {
            model: screen.r.columns || []
            Btn { required property var modelData; width: screen.r.byMethod ? 144 : 113; height: 48; size: 15; selected: modelData.on; text: modelData.name; onTapped: screen.app.reports.reportColumn(modelData.key) }
        }
    }
    Label {
        x: 8; y: 616; width: 600; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontMd; color: Theme.textMuted
        visible: !screen.pickingDate && !!screen.r.byMethod && !warning.text
        text: "The same amounts as in Close day. A sale paid two ways has no discount or tax of its own for each, so there are no such columns."
    }
    Label {
        id: warning
        x: 8; y: screen.r.byMethod ? 616 : 662; width: 600; height: screen.r.byMethod ? 72 : 32; wrapMode: Text.WordWrap; verticalAlignment: Text.AlignVCenter; font.bold: true; color: Theme.danger
        visible: !screen.pickingDate
        text: screen.st.message || screen.r.unfinished || ""
    }
    // Only as wide as Previous and the page number of the report, which do nothing at first: a double tap is safe.
    Btn { x: 8; y: 696; width: 320; height: 64; visible: !screen.pickingDate; primary: true; size: 22; text: "Show report"; onTapped: screen.app.reports.reportShow() }

    // ----- saved layouts -----
    Label { x: 624; y: 126; font.bold: true; text: "Saved layouts" }
    Label {
        x: 624; y: 160; width: 392; wrapMode: Text.WordWrap; color: Theme.textMuted
        visible: (screen.r.layouts || []).length === 0
        text: "None yet. Save what is chosen here under a name, to have it again in one tap."
    }
    Column {
        x: 624; y: 152; spacing: 8
        Repeater {
            model: screen.r.layouts || []
            Btn { required property var modelData; width: 392; selected: modelData.on; text: modelData.name; onTapped: screen.app.reports.reportPick(modelData.id) }
        }
    }
    Pager {
        x: 624; y: 476; buttonWidth: 120; labelWidth: 136
        visible: (screen.r.layoutPages || 1) > 1
        page: screen.r.layoutPage || 0
        pages: screen.r.layoutPages || 1
        onTurned: function(delta) { screen.app.reports.reportTurn(delta) }
    }
    Btn { x: 624; y: 552; width: 392; height: 64; visible: !screen.r.removing; enabled: !!screen.r.changed; text: screen.r.changed ? "Save changes to " + screen.r.layout : "Save changes"; onTapped: screen.app.reports.reportSaveChanges() }
    Btn { x: 624; y: 624; width: 392; height: 64; visible: !screen.r.removing; text: "Save as a new layout"; onTapped: screen.app.reports.reportSaveAs() }
    Btn { x: 624; y: 696; width: 392; height: 64; visible: !screen.r.removing; enabled: !!screen.r.layout; danger: true; text: "Delete this layout"; onTapped: screen.app.reports.reportRemove() }
    // Delete <layout> sits over Save changes (disabled once deleted) so a repeat tap cannot open Save as; Keep it stays over Delete this layout.
    Btn { x: 624; y: 552; width: 392; height: 64; visible: !!screen.r.removing; danger: true; selected: true; text: "Delete " + (screen.r.layout || ""); onTapped: screen.app.reports.reportConfirmRemove() }
    Btn { x: 624; y: 696; width: 392; height: 64; visible: !!screen.r.removing; text: "Keep it"; onTapped: screen.app.reports.reportKeep() }
}
