import QtQuick
import QtQuick.Controls as QQC
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PC
import "Locale.js" as L10n
import "TrackActions.js" as TrackActions

QQC.Dialog {
    id: queueDialog
    required property var controller
    property bool loading: false
    property bool supported: true
    property string reason: ""
    property string errorText: ""
    property var items: []
    property int currentIndex: -1
    readonly property color ink: Kirigami.Theme.textColor
    readonly property color secondaryInk: Qt.rgba(ink.r, ink.g, ink.b, 0.62)

    title: L10n.tr(Qt.locale(), "Up next")
    modal: true
    width: 332
    height: Math.min(400, parent ? Math.max(260, parent.height - 20) : 380)
    anchors.centerIn: parent

    function jumpItemId(item) {
        if (!item) return -1;
        if (typeof item.item_id === "number" && isFinite(item.item_id)) return item.item_id;
        if (typeof item.id === "number" && isFinite(item.id)) return item.id;
        return -1;
    }

    function canJump(item) {
        if (!controller || !controller.device || controller.device.transport === "spotify") return false;
        return jumpItemId(item) >= 0;
    }

    function applyQueueResponse(status, response) {
        queueDialog.loading = false;
        if (status === 200 && response) {
            queueDialog.supported = response.supported !== false;
            queueDialog.items = Array.isArray(response.items) ? response.items : [];
            queueDialog.currentIndex = typeof response.current_index === "number" ? response.current_index : -1;
            queueDialog.reason = response.reason || "";
            queueDialog.errorText = "";
        } else {
            queueDialog.items = [];
            queueDialog.supported = true;
            queueDialog.reason = "";
            queueDialog.errorText = (response && response.error)
                ? L10n.tr(Qt.locale(), response.error)
                : L10n.tr(Qt.locale(), "The speakers did not respond. Try again.");
        }
    }

    function refresh() {
        if (!controller || !controller.selectedId) return;
        loading = true;
        errorText = "";
        controller.request("GET", "queue?device=" + encodeURIComponent(controller.selectedId), null, function(status, response) {
            queueDialog.applyQueueResponse(status, response);
        });
    }

    onOpened: refresh()

    Timer {
        id: postJumpRefresh
        interval: 600
        onTriggered: if (queueDialog.visible) queueDialog.refresh()
    }

    footer: QQC.DialogButtonBox {
        QQC.Button {
            text: L10n.tr(Qt.locale(), "Refresh")
            icon.name: "view-refresh"
            enabled: !queueDialog.loading
            QQC.DialogButtonBox.buttonRole: QQC.DialogButtonBox.ActionRole
            onClicked: queueDialog.refresh()
        }
        QQC.Button {
            text: L10n.tr(Qt.locale(), "Close")
            QQC.DialogButtonBox.buttonRole: QQC.DialogButtonBox.RejectRole
        }
    }

    contentItem: ColumnLayout {
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            visible: queueDialog.loading && queueDialog.items.length === 0
            Layout.alignment: Qt.AlignHCenter
            spacing: 8
            QQC.BusyIndicator {
                running: parent.visible && !(queueDialog.controller && queueDialog.controller.reducedMotion)
                implicitWidth: 20
                implicitHeight: 20
            }
            PC.Label {
                text: L10n.tr(Qt.locale(), "Loading queue…")
                color: queueDialog.secondaryInk
                font.pixelSize: 12
            }
        }

        PC.Label {
            Layout.fillWidth: true
            visible: queueDialog.errorText.length > 0
            text: queueDialog.errorText
            color: Kirigami.Theme.negativeTextColor
            wrapMode: Text.WordWrap
            font.pixelSize: 12
        }

        PC.Label {
            Layout.fillWidth: true
            visible: !queueDialog.loading && !queueDialog.errorText && (!queueDialog.supported || queueDialog.items.length === 0)
            text: queueDialog.reason
                ? L10n.tr(Qt.locale(), queueDialog.reason)
                : (!queueDialog.supported
                    ? L10n.tr(Qt.locale(), "Queue is not available for this app.")
                    : L10n.tr(Qt.locale(), "No upcoming tracks in the queue."))
            color: queueDialog.secondaryInk
            wrapMode: Text.WordWrap
            font.pixelSize: 12
        }

        QQC.ScrollView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: queueDialog.items.length > 0
            contentWidth: availableWidth

            ColumnLayout {
                width: parent.width
                spacing: 6

                Repeater {
                    model: queueDialog.items
                    delegate: Rectangle {
                        id: queueRow
                        required property var modelData
                        required property int index
                        readonly property bool isCurrent: !!modelData.current || index === queueDialog.currentIndex
                        readonly property bool jumpable: queueDialog.canJump(modelData) && !isCurrent
                        readonly property string itemUrl: TrackActions.safeTrackUrl(modelData.url || "")
                        Layout.fillWidth: true
                        implicitHeight: rowLayout.implicitHeight + 14
                        radius: 10
                        color: isCurrent
                            ? Qt.rgba(Kirigami.Theme.highlightColor.r, Kirigami.Theme.highlightColor.g, Kirigami.Theme.highlightColor.b, 0.14)
                            : Qt.rgba(1, 1, 1, rowArea.containsMouse && jumpable ? 0.1 : 0.04)
                        border.color: isCurrent
                            ? Qt.rgba(Kirigami.Theme.highlightColor.r, Kirigami.Theme.highlightColor.g, Kirigami.Theme.highlightColor.b, 0.5)
                            : Qt.rgba(1, 1, 1, 0.08)

                        MouseArea {
                            id: rowArea
                            anchors.fill: parent
                            hoverEnabled: queueRow.jumpable
                            enabled: queueRow.jumpable
                            cursorShape: queueRow.jumpable ? Qt.PointingHandCursor : Qt.ArrowCursor
                            onClicked: {
                                queueDialog.controller.send("queue_jump", queueDialog.jumpItemId(queueRow.modelData));
                                postJumpRefresh.restart();
                            }
                        }

                        RowLayout {
                            id: rowLayout
                            anchors.fill: parent
                            anchors.margins: 7
                            spacing: 8

                            Kirigami.Icon {
                                source: queueRow.isCurrent ? "media-playback-start" : "view-media-playlist"
                                Layout.preferredWidth: 16
                                Layout.preferredHeight: 16
                                color: queueRow.isCurrent ? Kirigami.Theme.highlightColor : queueDialog.secondaryInk
                            }

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2
                                PC.Label {
                                    Layout.fillWidth: true
                                    text: queueRow.modelData.title || L10n.tr(Qt.locale(), "Untitled track")
                                    font.pixelSize: 12
                                    font.weight: queueRow.isCurrent ? Font.DemiBold : Font.Normal
                                    elide: Text.ElideRight
                                }
                                PC.Label {
                                    Layout.fillWidth: true
                                    visible: text.length > 0
                                    text: queueRow.modelData.artist || queueRow.modelData.album || ""
                                    color: queueDialog.secondaryInk
                                    font.pixelSize: 10
                                    elide: Text.ElideRight
                                }
                            }

                            PC.Label {
                                visible: Number(queueRow.modelData.duration) > 0
                                text: queueDialog.controller.formatTime(queueRow.modelData.duration)
                                color: queueDialog.secondaryInk
                                font.pixelSize: 10
                                font.family: "monospace"
                            }

                            QQC.ToolButton {
                                visible: queueRow.itemUrl.length > 0
                                icon.name: "open-link-symbolic"
                                implicitWidth: 24
                                implicitHeight: 24
                                padding: 2
                                QQC.ToolTip.visible: hovered
                                QQC.ToolTip.text: L10n.tr(Qt.locale(), "Open track")
                                Accessible.name: L10n.tr(Qt.locale(), "Open track")
                                onClicked: Qt.openUrlExternally(queueRow.itemUrl)
                            }
                        }
                    }
                }
            }
        }
    }
}
