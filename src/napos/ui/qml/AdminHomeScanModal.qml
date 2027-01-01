pragma ComponentBehavior: Bound
import QtQuick

// Three-choice prompt when a known product barcode is scanned on Admin home.
ModalOverlay {
    id: modal
    required property Controller app
    property var prompt: modal.app.navigation.adminHomeScan || ({})
    dialogWidth: 560
    dialogHeight: 418

    Label {
        objectName: "adminHomeScanTitle"
        x: 24
        y: 20
        width: 512
        height: 30
        verticalAlignment: Text.AlignVCenter
        font.pixelSize: Theme.fontTitle
        font.bold: true
        color: Theme.textPrimary
        text: "Product barcode scanned"
    }

    Rectangle {
        objectName: "adminHomeScanCard"
        x: 24
        y: 62
        width: 512
        height: 100
        radius: Theme.radiusMd
        color: Theme.surfaceMuted
        border.color: Theme.border
        border.width: 1

        Column {
            x: 16
            width: 480
            anchors.verticalCenter: parent.verticalCenter
            spacing: 6

            Label {
                objectName: "adminHomeScanProductName"
                width: parent.width
                font.pixelSize: Theme.fontH2
                font.bold: true
                color: Theme.textPrimary
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                elide: Text.ElideRight
                text: modal.prompt.name || ""
            }

            Label {
                objectName: "adminHomeScanProductDetail"
                width: parent.width
                font.pixelSize: Theme.fontMd
                color: Theme.textSubtle
                elide: Text.ElideRight
                text: modal.prompt.detail || ""
            }
        }
    }

    Column {
        x: 24
        y: 178
        width: 512
        spacing: 12

        Btn {
            objectName: "adminHomeScanAddBtn"
            width: 512
            height: 64
            primary: true
            text: "Add to sale"
            note: modal.prompt.addNote || ""
            onTapped: modal.app.addAdminHomeScanToSale()
        }

        Btn {
            objectName: "adminHomeScanProductsBtn"
            width: 512
            height: 64
            text: "Find in Products"
            note: "Open this product in Admin Products"
            onTapped: modal.app.findAdminHomeScanInProducts()
        }

        Btn {
            objectName: "adminHomeScanStayBtn"
            width: 512
            height: 64
            text: "Stay in Admin"
            note: "Close without making changes"
            onTapped: modal.app.dismissAdminHomeScan()
        }
    }
}
