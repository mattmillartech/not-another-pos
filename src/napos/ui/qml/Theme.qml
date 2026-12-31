pragma ComponentBehavior: Bound
pragma Singleton
import QtQuick

QtObject {
    readonly property string receiptFamily: Qt.platform.os === "windows"
        ? (Qt.fontFamilies().includes("Consolas") ? "Consolas" : "Courier New") : "DejaVu Sans Mono"
    // Window, canvas, and surfaces
    property color windowBg: "#20262c"
    property color canvasBg: "#eef1f4"
    property color surface: "#ffffff"
    property color surfaceMuted: "#f4f6f8"
    property color surfacePressed: "#dbe2e9"
    property color surfaceDisabled: "#dde1e5"
    property color surfaceSelected: "#dce6ef"
    property color surfaceSelectedPressed: "#c9d8e6"
    property color surfaceRowAlt: "#e6eaee"

    // Brand and semantic accents
    property color primary: "#14633f"
    property color primaryPressed: "#0f4e32"
    property color selected: "#1f3b57"
    property color selectedPressed: "#162b40"
    property color adminHeader: "#6b2d0f"
    property color danger: "#a3261b"
    property color dangerPressed: "#871f16"
    property color bannerHighlight: "#ffd76a"

    // Button edges, and the faces and borders the states add
    property color primaryEdge: "#0b3d27"
    property color selectedEdge: "#12273b"
    property color dangerEdge: "#6f1912"
    property color dangerSurfacePressed: "#fbe9e7"
    property color disabledBorder: "#8b949e"

    // Status and alert surfaces, borders, and text
    property color dangerSurface: "#fdf0ee"
    property color dangerBorder: "#f5c2be"
    property color warningSurface: "#fff8eb"
    property color warningSurfacePressed: "#fde7c4"
    property color warningBanner: "#fff3cd"
    property color warningBorder: "#b35900"
    property color warningText: "#8a4b08"
    property color successSurface: "#edf7ed"
    property color successBorder: "#2e7d32"
    property color successText: "#1f5c24"

    // Text colors
    property color textPrimary: "#16202a"
    property color textSecondary: "#374151"
    property color textMuted: "#4a545e"
    property color textSubtle: "#5b6670"
    property color textDisabled: "#4f5862"
    property color textOnDark: "#ffffff"

    // Borders and dividers
    property color border: "#6b7580"
    property color borderSubtle: "#c3cad1"
    property color divider: "#d8dee4"
    property color scrollbarThumb: "#6b7580"
    property color focusRing: "#0b57d0"
    property color focusRingOnDark: "#ffd76a"

    // Overlay scrims
    property color scrimModal: "#99000000"
    property color scrimBusy: "#66000000"

    function applyPalette(palette) {
        if (!palette)
            return
        if (palette.windowBg) windowBg = palette.windowBg
        if (palette.canvasBg) canvasBg = palette.canvasBg
        if (palette.surface) surface = palette.surface
        if (palette.surfaceMuted) surfaceMuted = palette.surfaceMuted
        if (palette.surfacePressed) surfacePressed = palette.surfacePressed
        if (palette.surfaceDisabled) surfaceDisabled = palette.surfaceDisabled
        if (palette.surfaceSelected) surfaceSelected = palette.surfaceSelected
        if (palette.surfaceSelectedPressed) surfaceSelectedPressed = palette.surfaceSelectedPressed
        if (palette.surfaceRowAlt) surfaceRowAlt = palette.surfaceRowAlt
        if (palette.primary) primary = palette.primary
        if (palette.primaryPressed) primaryPressed = palette.primaryPressed
        if (palette.selected) selected = palette.selected
        if (palette.selectedPressed) selectedPressed = palette.selectedPressed
        if (palette.adminHeader) adminHeader = palette.adminHeader
        if (palette.danger) danger = palette.danger
        if (palette.dangerPressed) dangerPressed = palette.dangerPressed
        if (palette.bannerHighlight) bannerHighlight = palette.bannerHighlight
        if (palette.primaryEdge) primaryEdge = palette.primaryEdge
        if (palette.selectedEdge) selectedEdge = palette.selectedEdge
        if (palette.dangerEdge) dangerEdge = palette.dangerEdge
        if (palette.dangerSurfacePressed) dangerSurfacePressed = palette.dangerSurfacePressed
        if (palette.disabledBorder) disabledBorder = palette.disabledBorder
        if (palette.dangerSurface) dangerSurface = palette.dangerSurface
        if (palette.dangerBorder) dangerBorder = palette.dangerBorder
        if (palette.warningSurface) warningSurface = palette.warningSurface
        if (palette.warningSurfacePressed) warningSurfacePressed = palette.warningSurfacePressed
        if (palette.warningBanner) warningBanner = palette.warningBanner
        if (palette.warningBorder) warningBorder = palette.warningBorder
        if (palette.warningText) warningText = palette.warningText
        if (palette.successSurface) successSurface = palette.successSurface
        if (palette.successBorder) successBorder = palette.successBorder
        if (palette.successText) successText = palette.successText
        if (palette.textPrimary) textPrimary = palette.textPrimary
        if (palette.textSecondary) textSecondary = palette.textSecondary
        if (palette.textMuted) textMuted = palette.textMuted
        if (palette.textSubtle) textSubtle = palette.textSubtle
        if (palette.textDisabled) textDisabled = palette.textDisabled
        if (palette.textOnDark) textOnDark = palette.textOnDark
        if (palette.border) border = palette.border
        if (palette.borderSubtle) borderSubtle = palette.borderSubtle
        if (palette.divider) divider = palette.divider
        if (palette.scrimModal) scrimModal = palette.scrimModal
        if (palette.scrimBusy) scrimBusy = palette.scrimBusy
    }

    // Typography scale
    readonly property int fontXs: 12
    readonly property int fontSm: 14
    readonly property int fontBodySm: 15
    readonly property int fontMd: 16
    readonly property int fontBody: 18
    readonly property int fontLg: 20
    readonly property int fontTitle: 22
    readonly property int fontHeading: 24
    readonly property int fontH2: 28
    readonly property int fontH1: 32
    readonly property int fontDisplaySm: 36
    readonly property int fontDisplayMd: 40
    readonly property int fontDisplayLg: 48
    readonly property int fontDisplayXl: 56
    readonly property int fontChange: 60
    readonly property int fontHero: 64

    // Corner radii
    readonly property int radiusSm: 4
    readonly property int radiusMd: 8
    readonly property int radiusLg: 12

    // Spacing scale
    readonly property int spaceXs: 4
    readonly property int spaceSm: 8
    readonly property int spaceMd: 12
    readonly property int spaceLg: 16
}
