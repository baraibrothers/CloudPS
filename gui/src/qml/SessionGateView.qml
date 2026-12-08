import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material

import org.streetpea.chiaking

Rectangle {
    id: view
    color: "#000000"
    property bool allowClose: true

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
            color: Chiaki.sessionServer.busy ? "#ffb4b4" : "#3ecf8e"
            text: Chiaki.sessionServer.busy
                  ? qsTr("Time until free: %1s").arg(Chiaki.sessionServer.secondsRemaining)
                  : qsTr("Session time left: %1s").arg(Chiaki.sessionServer.secondsRemaining)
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
