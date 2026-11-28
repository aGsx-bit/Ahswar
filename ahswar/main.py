from __future__ import annotations

import argparse
import sys
import time

from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication

from . import __app_name__
from .core.settings import AppSettings
from .core.win32 import is_admin, set_app_user_model_id
from .ui.window import AhswarWindow

_PIPE_NAME = "AhswarSingleInstancePipe_v1"

def _query_ipc(payload: bytes, timeout_ms: int = 220) -> str | None:
    sock = QLocalSocket()
    sock.connectToServer(_PIPE_NAME)
    if not sock.waitForConnected(timeout_ms):
        return None
    sock.write(payload)
    sock.flush()
    sock.waitForBytesWritten(250)
    reply = ""
    if sock.waitForReadyRead(250):
        reply = bytes(sock.readAll()).decode("utf-8", errors="replace")
    sock.disconnectFromServer()
    return reply

def _handle_existing_instance(initial_query: str, background: bool, am_admin: bool, force_elevated: bool) -> bool:
    role = _query_ipc(b"PING")
    if role is None:
        return False

    if (am_admin or force_elevated) and role == "USER":
        for _ in range(12):
            if _query_ipc(b"QUIT", timeout_ms=150) is None:
                break
            time.sleep(0.12)
        return False

    if background:
        _query_ipc(b"NOOP")
    elif initial_query:
        _query_ipc(("SEARCH:" + initial_query).encode("utf-8"))
    else:
        _query_ipc(b"SHOW")
    return True

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ahswar", add_help=True)
    parser.add_argument("-s", "--search", default="", help="Initial search query")
    parser.add_argument("--background", "--minimized", action="store_true", help="Start minimized in system tray")
    parser.add_argument("--elevated", action="store_true", help="Relaunched with elevation for NTFS MFT mode")
    parser.add_argument("query", nargs="*", help="Optional initial search text")
    args, qt_args = parser.parse_known_args(argv)

    initial_query = args.search or " ".join(args.query).strip()
    am_admin = is_admin()

    set_app_user_model_id("Ahswar.FileSearch.Desktop")
    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName(__app_name__)
    app.setQuitOnLastWindowClosed(False)

    if _handle_existing_instance(initial_query, args.background, am_admin, args.elevated):
        return 0

    server = QLocalServer(app)
    server.setSocketOptions(QLocalServer.SocketOption.WorldAccessOption)
    QLocalServer.removeServer(_PIPE_NAME)
    server.listen(_PIPE_NAME)

    settings = AppSettings.load()
    win = AhswarWindow(settings, force_scan=args.elevated)
    win.set_ipc_server(server, _PIPE_NAME)

    def on_ipc_connection() -> None:
        conn = server.nextPendingConnection()
        if conn is None:
            return
        if conn.waitForReadyRead(220):
            msg = bytes(conn.readAll()).decode("utf-8", errors="replace")
            if msg == "PING":
                conn.write(b"ADMIN" if am_admin else b"USER")
                conn.flush()
                conn.waitForBytesWritten(150)
            elif msg == "SHOW":
                conn.write(b"OK")
                conn.flush()
                win._restore_from_tray()
            elif msg.startswith("SEARCH:"):
                conn.write(b"OK")
                conn.flush()
                win._restore_from_tray()
                win._search_input.setText(msg[7:])
            elif msg == "QUIT":
                conn.write(b"BYE")
                conn.flush()
                conn.waitForBytesWritten(100)
                win._allow_real_quit = True
                server.close()
                QLocalServer.removeServer(_PIPE_NAME)
                win._stop_background_workers()
                if hasattr(win, "_tray"):
                    win._tray.hide()
                win.hide()
                QApplication.quit()
        conn.close()

    server.newConnection.connect(on_ipc_connection)

    if initial_query:
        win._search_input.setText(initial_query)

    if not args.background:
        win.show()

    return app.exec()

if __name__ == "__main__":
    raise SystemExit(main())
