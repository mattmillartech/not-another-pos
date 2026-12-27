pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var a: screen.v.admin
    Header { app: screen.app; title: "ADMIN  \u00b7  Products"; admin: true; bannerRight: 444 }
    Image {
        x: 452; y: 4; width: 48; height: 48; source: screen.a.picture || ""
        fillMode: Image.PreserveAspectFit
        visible: !detail.busy
    }
    Btn {
        x: 508; y: 4; width: 162; height: 48; visible: !detail.busy
        text: screen.a.picture ? "Change picture" : "Add picture"
        onTapped: screen.app.openPictures()
    }
    Btn {
        x: 678; y: 4; width: 162; height: 48; visible: !detail.busy && !!screen.a.picture
        text: "Remove picture"
        onTapped: screen.app.removePicture()
    }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: screen.app.go("sell") }
    Row {
        x: 8
        y: 64
        spacing: 8
        Repeater {
            model: screen.v.hasAgent ? ["Products", "Sales", "Invoices", "Payouts", "Reports", "Settings", "Agent proposals"]
                                     : ["Products", "Sales", "Invoices", "Payouts", "Reports", "Settings"]
            Btn {
                required property var modelData
                width: screen.v.hasAgent ? 137 : 161
                text: modelData === "Agent proposals" && screen.v.agentPending ? modelData + " (" + screen.v.agentPending + ")" : modelData
                selected: modelData === "Products"
                onTapped: {
                    if (modelData === "Reports") screen.app.go("reports")
                    if (modelData === "Sales") screen.app.go("refund")
                    if (modelData === "Invoices") screen.app.go("invoices")
                    if (modelData === "Payouts") screen.app.go("payouts")
                    if (modelData === "Settings") screen.app.go("settings")
                    if (modelData === "Agent proposals") screen.app.go("agent")
                }
            }
        }
    }
    Column {
        x: 8
        y: 128
        spacing: 8
        Repeater {
            model: screen.a.list
            Btn {
                required property var modelData
                width: 500
                height: 62
                size: 17
                selected: modelData.on
                text: modelData.name + "   " + modelData.price
                onTapped: screen.app.pick(modelData.key)
            }
        }
    }
    Pager {
        x: 8
        y: 696
        buttonWidth: 160
        labelWidth: 164
        barHeight: 64
        page: screen.a.page
        pages: screen.a.pages
        onTurned: function(delta) { screen.app.turnAdmin(delta) }
    }
    Item {
        x: 532
        y: 128
        width: 480
        height: 630
        property bool busy: screen.a.pricing || screen.a.receiving || screen.a.correcting || !!screen.a.editingTare || !!screen.a.attaching || !!screen.a.marking
        id: detail
        Label {
            width: 344
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
            font.pixelSize: 24
            font.bold: true
            text: screen.a.newName ? ("New: " + screen.a.newName + (screen.a.newBarcode ? " (" + screen.a.newBarcode + ")" : "")) : screen.a.attaching && !screen.a.attachPicked ? "Pick a product on the left" : screen.a.name
        }
        Btn { x: 360; width: 120; height: 52; visible: !detail.busy; text: "Rename"; onTapped: screen.app.renameProduct() }

        Column {
            y: 64
            spacing: 8
            visible: !detail.busy
            Row {
                spacing: 8
                Btn { width: 232; height: 54; size: 22; text: screen.a.price; onTapped: screen.app.editPrice() }
                Btn { width: 240; height: 54; enabled: screen.a.taxOn; text: screen.a.taxOn ? screen.a.taxChoice : "Tax is off"; onTapped: screen.app.cycleTax() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 54; text: "Category: " + screen.a.category; onTapped: screen.app.cycleCategory() }
                Btn { width: 240; height: 54; selected: screen.a.weighed; text: screen.a.weighed ? "Sold by weight: yes" : "Sold by weight: no"; onTapped: screen.app.toggleWeighed() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 54; enabled: screen.a.marks.length > 0; selected: screen.a.marks.some(function(mark) { return mark.on }); text: screen.a.marksText; onTapped: screen.app.openMarks() }
                Btn { width: 240; height: 54; selected: screen.a.hidden; text: screen.a.hidden ? "Hidden from sale screen" : "On the sale screen"; onTapped: screen.app.toggleHidden() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 54; selected: screen.a.counted; text: screen.a.counted ? "Count stock: on" : "Count stock: off"; onTapped: screen.app.toggleCounted() }
                Btn { width: 240; height: 54; size: 16; text: "Barcode: " + (screen.a.barcode || "none"); onTapped: screen.app.editBarcode() }
            }
            Btn { width: 480; height: 48; visible: !!screen.a.weighed; text: "Default tare: " + (screen.a.tareText || "none"); onTapped: screen.app.editTare() }
            Label { visible: screen.a.counted; font.pixelSize: 24; text: "In stock: " + screen.a.stock }
            Row {
                spacing: 8
                visible: screen.a.counted
                Btn { width: 232; height: 56; text: "Receive stock"; onTapped: screen.app.startReceive() }
                Btn { width: 240; height: 56; text: "Correct count"; onTapped: screen.app.startCorrection() }
            }
        }
        Row {
            y: 488
            spacing: 8
            visible: !detail.busy
            Btn { width: 156; height: 60; text: "Import CSV"; onTapped: screen.app.go("import") }
            Btn { width: 156; height: 60; text: "Export template"; onTapped: screen.app.exportTemplate() }
            Btn { width: 152; height: 60; text: "Export CSV"; onTapped: screen.app.exportCatalog() }
        }
        Btn { y: 556; width: 232; height: 64; primary: true; visible: !detail.busy; text: "New product"; onTapped: screen.app.newProduct() }
        Label { x: 244; y: 556; width: 236; visible: !detail.busy; wrapMode: Text.WordWrap; color: screen.v.message ? "#a3261b" : "#14633f"; font.bold: true; text: screen.v.message || screen.v.adminNotice }

        Column {
            y: 72
            width: 480
            spacing: 16
            visible: !!screen.a.attaching
            Label { width: 480; font.pixelSize: 22; text: "Scanned code " + screen.a.attaching }
            Label {
                width: 480
                wrapMode: Text.WordWrap
                color: "#4a545e"
                text: !screen.a.attachPicked ? "Its barcode will be this code from then on."
                    : screen.a.barcode ? "Its barcode is " + screen.a.barcode + " now. This one will replace it, and the old one stops working."
                    : "It has no barcode yet."
            }
            Row {
                spacing: 8
                Btn { width: 328; height: 72; primary: true; text: screen.a.attachPicked ? "Save as its barcode" : "Pick a product first"; enabled: !!screen.a.attachPicked; onTapped: screen.app.saveAttached() }
                Btn { width: 144; height: 72; text: "Cancel"; onTapped: screen.app.cancelAttach() }
            }
            Message { app: screen.app; width: 480 }
        }

        Column {
            y: 64
            spacing: 8
            visible: !!screen.a.marking
            Label { width: 480; wrapMode: Text.WordWrap; text: "Which of these may pay for it? Tap another product to go on to it." }
            Repeater {
                model: screen.a.marking ? screen.a.marks : []
                Btn { required property var modelData; width: 480; height: 48; selected: modelData.on; text: modelData.name + (modelData.on ? ": yes" : ": no"); onTapped: screen.app.markProduct(modelData.key) }
            }
            Btn { width: 480; height: 56; primary: true; text: "Done"; onTapped: screen.app.closeMarks() }
            Label { width: 480; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
        }

        Item {
            y: 64
            width: 480
            height: 560
            visible: detail.busy && !screen.a.correcting && !screen.a.attaching && !screen.a.marking
            Label {
                font.pixelSize: 30
                text: screen.a.editingTare
                    ? "Default tare (" + (screen.a.unit || "") + "): " + (screen.v.entry || "0")
                    : screen.a.receiving
                        ? "Receive " + (screen.v.entry || "0") + (screen.a.unit ? " " + screen.a.unit : "")
                        : "Price $" + (screen.v.entry || "0")
            }
            Keypad { app: screen.app; y: 52; keyHeight: 64 }
            Btn {
                y: 348; width: 328; height: 64; primary: true
                text: screen.a.editingTare ? "Save tare" : screen.a.receiving ? "Receive stock" : "Save price"
                enabled: screen.v.entry !== ""
                onTapped: screen.a.editingTare ? screen.app.saveTare() : screen.a.receiving ? screen.app.saveReceive() : screen.app.savePrice()
            }
            Btn { x: 336; y: 348; width: 128; height: 64; text: "Cancel"; onTapped: screen.app.pick(screen.a.key) }
            Label { y: 424; width: 464; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
        }

        Item {
            y: 64
            width: 480
            height: 560
            visible: screen.a.correcting
            Label { font.pixelSize: 28; font.bold: true; text: "New count: " + (screen.v.entry || "0") + (screen.a.unit ? " " + screen.a.unit : "") }
            Row {
                y: 40
                spacing: 6
                Grid {
                    columns: 2
                    spacing: 6
                    Repeater {
                        model: screen.a.correctionReasons
                        Btn {
                            required property var modelData
                            width: 152; height: 48; size: 16
                            selected: screen.a.correctionReason === modelData
                            text: modelData
                            onTapped: screen.app.setCorrectionReason(modelData)
                        }
                    }
                }
                Btn {
                    width: 156; height: 102; size: 16
                    text: "Type reason"
                    onTapped: screen.app.editCorrectionReason()
                }
            }
            Label {
                y: 150
                width: 472
                elide: Text.ElideRight
                color: screen.a.correctionReason ? "#16202a" : "#a3261b"
                text: screen.a.correctionReason ? "Reason: " + screen.a.correctionReason : "Choose or type a reason (required)"
            }
            Keypad { app: screen.app; y: 180; keyHeight: 54 }
            Btn {
                y: 432; width: 328; height: 60; primary: true
                text: "Save count"
                enabled: screen.v.entry !== "" && !!screen.a.correctionReason
                onTapped: screen.app.saveCorrection()
            }
            Btn { x: 336; y: 432; width: 128; height: 60; text: "Cancel"; onTapped: screen.app.pick(screen.a.key) }
            Label { y: 500; width: 464; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
        }
    }
    PicturePicker {
        app: screen.app
        anchors.fill: parent
        z: 2
        visible: !!screen.a.pictures.open
        pictures: screen.a.pictures
        productName: screen.a.name
        message: screen.v.message
    }
}
