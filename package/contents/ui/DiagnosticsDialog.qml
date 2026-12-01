import QtQuick
import QtQuick.Controls as QQC
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PC
import "Locale.js" as L10n

QQC.Dialog {
    id: diagDialog
    required property var controller
    property bool copied: false
    readonly property var device: (controller && controller.device) ? controller.device : ({})
    readonly property var diag: (device && device.diagnostics) ? device.diagnostics : ({})
    readonly property color ink: Kirigami.Theme.textColor
    readonly property color secondaryInk: Qt.rgba(ink.r, ink.g, ink.b, 0.62)
    readonly property string supportedCommandsText: {
        var list = diag && Array.isArray(diag.supported_commands) ? diag.supported_commands : [];
        return list.length ? list.join(", ") : L10n.tr(Qt.locale(), "None");
    }

    title: L10n.tr(Qt.locale(), "Device info")
    modal: true
    width: 332
    anchors.centerIn: parent
    onOpened: copied = false

    function summaryText() {
        return [
            L10n.tr(Qt.locale(), "Speaker") + ": " + (device.name || "—"),
            L10n.tr(Qt.locale(), "Model") + ": " + (diag.model || device.model || "—"),
            L10n.tr(Qt.locale(), "Connection") + ": " + (diag.connection || device.connection || "—"),
            L10n.tr(Qt.locale(), "Transport") + ": " + (diag.transport || device.transport || "—"),
            L10n.tr(Qt.locale(), "Service") + ": " + (diag.service || device.service || "—"),
            L10n.tr(Qt.locale(), "App") + ": " + (device.app || "—"),
            L10n.tr(Qt.locale(), "App ID") + ": " + (diag.app_id || "—"),
            L10n.tr(Qt.locale(), "Supported commands") + ": " + supportedCommandsText
        ].join("\n");
    }

    function copySummary() {
        clipboardHelper.text = summaryText();
        clipboardHelper.selectAll();
        clipboardHelper.copy();
        clipboardHelper.text = "";
        copied = true;
        resetCopied.restart();
    }

    Timer {
        id: resetCopied
        interval: 2000
        onTriggered: diagDialog.copied = false
    }

    TextEdit {
        id: clipboardHelper
        visible: false
    }

    footer: QQC.DialogButtonBox {
        QQC.Button {
            text: diagDialog.copied ? L10n.tr(Qt.locale(), "Copied") : L10n.tr(Qt.locale(), "Copy info")
            icon.name: "edit-copy"
            QQC.DialogButtonBox.buttonRole: QQC.DialogButtonBox.ActionRole
            onClicked: diagDialog.copySummary()
        }
        QQC.Button {
            text: L10n.tr(Qt.locale(), "Close")
            QQC.DialogButtonBox.buttonRole: QQC.DialogButtonBox.RejectRole
        }
    }

    component InfoRow: RowLayout {
        id: infoRow
        property string label: ""
        property string value: ""
        Layout.fillWidth: true
        spacing: 10
        PC.Label {
            text: infoRow.label
            color: diagDialog.secondaryInk
            font.pixelSize: 11
            Layout.preferredWidth: 116
            Layout.alignment: Qt.AlignTop
            wrapMode: Text.WordWrap
        }
        PC.Label {
            text: infoRow.value || "—"
            font.pixelSize: 11
            Layout.fillWidth: true
            wrapMode: Text.Wrap
        }
    }

    contentItem: ColumnLayout {
        spacing: 6
        InfoRow { label: L10n.tr(Qt.locale(), "Speaker"); value: diagDialog.device.name || "—" }
        InfoRow { label: L10n.tr(Qt.locale(), "Model"); value: diagDialog.diag.model || diagDialog.device.model || "—" }
        InfoRow { label: L10n.tr(Qt.locale(), "Connection"); value: diagDialog.diag.connection || diagDialog.device.connection || "—" }
        InfoRow { label: L10n.tr(Qt.locale(), "Transport"); value: diagDialog.diag.transport || diagDialog.device.transport || "—" }
        InfoRow { label: L10n.tr(Qt.locale(), "Service"); value: diagDialog.diag.service || diagDialog.device.service || "—" }
        InfoRow { label: L10n.tr(Qt.locale(), "App"); value: diagDialog.device.app || "—" }
        InfoRow { label: L10n.tr(Qt.locale(), "App ID"); value: diagDialog.diag.app_id || "—" }
        InfoRow { label: L10n.tr(Qt.locale(), "Supported commands"); value: diagDialog.supportedCommandsText }
    }
}
