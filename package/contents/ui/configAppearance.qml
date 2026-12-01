import "Locale.js" as L10n
import QtQuick
import QtQuick.Controls as QQC
import QtQuick.Layouts
import org.kde.kcmutils as KCM
import org.kde.kirigami as Kirigami

KCM.SimpleKCM {
    property real cfg_glassOpacity
    property bool cfg_reduceMotion
    property bool cfg_showPanelTrack
    property bool cfg_showPanelVolume

    Kirigami.FormLayout {
        QQC.Slider {
            Kirigami.FormData.label: L10n.tr(Qt.locale(), "Surface opacity:")
            from: 0.4
            to: 1
            stepSize: 0.02
            value: cfg_glassOpacity
            onMoved: cfg_glassOpacity = value
        }
        QQC.CheckBox {
            text: L10n.tr(Qt.locale(), "Reduce animations")
            checked: cfg_reduceMotion
            onToggled: cfg_reduceMotion = checked
        }
        QQC.CheckBox {
            Kirigami.FormData.label: L10n.tr(Qt.locale(), "Panel label:")
            text: L10n.tr(Qt.locale(), "Show current track on panel")
            checked: cfg_showPanelTrack
            onToggled: cfg_showPanelTrack = checked
        }
        QQC.CheckBox {
            text: L10n.tr(Qt.locale(), "Show volume on panel")
            checked: cfg_showPanelVolume
            onToggled: cfg_showPanelVolume = checked
        }
        QQC.Label {
            Layout.maximumWidth: 380
            text: L10n.tr(Qt.locale(), "Colours and fonts follow your Plasma theme. Background blur follows your desktop's transparency settings.")
            wrapMode: Text.WordWrap
        }
        Kirigami.Separator {
            Kirigami.FormData.isSection: true
            Kirigami.FormData.label: L10n.tr(Qt.locale(), "Global shortcuts")
        }
        QQC.Label {
            Layout.maximumWidth: 380
            text: L10n.tr(Qt.locale(), "Bind these commands in System Settings → Keyboard → Shortcuts:")
            wrapMode: Text.WordWrap
        }
        QQC.TextArea {
            Layout.fillWidth: true
            Layout.maximumWidth: 440
            readOnly: true
            selectByMouse: true
            wrapMode: TextEdit.NoWrap
            font.family: "monospace"
            font.pixelSize: 11
            text: [
                "qdbus6 org.kcromecast.Service /org/kcromecast/Control org.kcromecast.Control.Toggle",
                "qdbus6 org.kcromecast.Service /org/kcromecast/Control org.kcromecast.Control.Next",
                "qdbus6 org.kcromecast.Service /org/kcromecast/Control org.kcromecast.Control.Previous",
                "qdbus6 org.kcromecast.Service /org/kcromecast/Control org.kcromecast.Control.SeekDelta 10",
                "qdbus6 org.kcromecast.Service /org/kcromecast/Control org.kcromecast.Control.VolumeDelta 5",
                "qdbus6 org.kcromecast.Service /org/kcromecast/Control org.kcromecast.Control.Mute",
                "qdbus6 org.kcromecast.Service /org/kcromecast/Control org.kcromecast.Control.Rate like",
                "qdbus6 org.kcromecast.Service /org/kcromecast/Control org.kcromecast.Control.Recover"
            ].join("\n")
            Accessible.name: L10n.tr(Qt.locale(), "Global shortcuts")
        }
    }
}
