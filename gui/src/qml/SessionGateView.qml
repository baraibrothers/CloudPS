import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material

import org.streetpea.chiaking

Rectangle {
    id: view
    color: "#000000"
    property bool allowClose: true

    function formatHms(totalSec) {
        var s = Math.max(0, Math.floor(Number(totalSec) || 0));
        var h = Math.floor(s / 3600);
        var m = Math.floor((s % 3600) / 60);
        var sec = s % 60;
        var parts = [];
        if (h > 0)
            parts.push(qsTr("%1 hr").arg(h));
        if (m > 0 || h > 0)
            parts.push(qsTr("%1 min").arg(m));
        parts.push(qsTr("%1 sec").arg(sec));
        return parts.join(" ");
    }

    function stop() {
        Chiaki.cancelManagedSession();
        root.showMainView();
    }

    Component.onCompleted: {
        Chiaki.startManagedSession();
    }

    Keys.onEscapePressed: view.stop()

    Shortcut {
        sequence: "Ctrl+Q"
        onActivated: view.stop()
    }

    Column {
        anchors.centerIn: parent
        spacing: 16
        width: Math.min(parent.width - 80, 520)

        Image {
            anchors.horizontalCenter: parent.horizontalCenter
            source: "qrc:/icons/cloudps-logo.png"
            fillMode: Image.PreserveAspectFit
            width: Math.min(parent.width, 360)
            height: 72
        }

        Label {
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: 26
            font.bold: true
            color: "#ffffff"
            text: qsTr("CloudPS Session")
        }

        Label {
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            color: "#9bb0c7"
            text: Chiaki.sessionServer.systemUsername
                  ? qsTr("Device: %1").arg(Chiaki.sessionServer.systemUsername)
                  : qsTr("Preparing…")
        }

        BusyIndicator {
            anchors.horizontalCenter: parent.horizontalCenter
            running: Chiaki.sessionServer.state !== "error" && Chiaki.sessionServer.state !== "cancelled"
            width: 64
            height: 64
        }

        Label {
            width: parent.width
            wrapMode: Text.WordWrap
            horizontalAlignment: Text.AlignHCenter
            color: "#ffffff"
            text: Chiaki.sessionServer.message
        }

        Label {
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            visible: Chiaki.sessionServer.secondsRemaining > 0
            font.pixelSize: 22
            font.bold: true
            color: Chiaki.sessionServer.busy ? "#ffb4b4" : "#3ecf8e"
            text: {
                const rem = Chiaki.sessionServer.secondsRemaining;
                const hms = view.formatHms(rem);
                if (Chiaki.sessionServer.busy)
                    return qsTr("PS5 busy — free in %1").arg(hms);
                if (Chiaki.sessionServer.state === "pending" || Chiaki.sessionServer.state === "paused")
                    return qsTr("Time left: %1").arg(hms);
                return qsTr("Session time left: %1").arg(hms);
            }
        }

        Label {
            width: parent.width
            wrapMode: Text.WordWrap
            horizontalAlignment: Text.AlignHCenter
            visible: Chiaki.sessionServer.secondsRemaining > 0
                     && (Chiaki.sessionServer.state === "pending" || Chiaki.sessionServer.state === "paused")
            color: "#9bb0c7"
            text: qsTr("Admin must Accept to resume. No PS5 credentials are stored on this PC.")
        }

        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 12

            Button {
                text: qsTr("Retry")
                visible: Chiaki.sessionServer.state === "error" || Chiaki.sessionServer.state === "cancelled"
                onClicked: Chiaki.sessionServer.retry()
            }

            Button {
                text: qsTr("Cancel")
                onClicked: view.stop()
            }
        }
    }

    Connections {
        target: Chiaki
        function onSessionChanged(session) {
            if (session)
                root.showStreamView();
        }
    }
}
