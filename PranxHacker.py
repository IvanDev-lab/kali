#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pranx Hacker Simulator — edición escritorio 100% offline.

Este programa abre el simulador en una ventana nativa de Qt WebEngine.
No necesita navegador, no arranca un servidor, no usa Wi-Fi ni Internet:
todos los recursos están dentro de la carpeta "web".

Incluye una terminal real integrada (xterm) con la misma estética verde
y negra del simulador.

Uso:
    python3 PranxHacker.py

Atajos:
    F11        Pantalla completa
    Ctrl+`     Mostrar / ocultar la terminal
    Ctrl+Q     Salir
"""

from pathlib import Path
import getpass
import os
import shutil
import socket
import sys

# xterm solo puede incrustarse en ventanas X11. En KDE/Wayland se usa
# XWayland, así que forzamos el plugin xcb antes de crear QApplication.
if sys.platform.startswith("linux") and os.environ.get("DISPLAY") and shutil.which("xterm"):
    os.environ["QT_QPA_PLATFORM"] = "xcb"

from PyQt6.QtCore import (
    QObject,
    QProcess,
    QProcessEnvironment,
    QSize,
    Qt,
    QTimer,
    QUrl,
    pyqtSlot,
)
from PyQt6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QKeySequence,
    QPalette,
    QShortcut,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QApplication,
    QDockWidget,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineSettings,
    QWebEngineUrlRequestInterceptor,
)
from PyQt6.QtWebEngineWidgets import QWebEngineView

BASE_DIR = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
WEB_DIR = (BASE_DIR / "web").resolve()
INDEX = WEB_DIR / "hacker" / "simulador" / "index.html"
ICON = BASE_DIR / "icon.png"
if sys.platform.startswith("win"):
    # En el .exe de un solo archivo la carpeta de la app es temporal:
    # guardamos los datos del perfil en LOCALAPPDATA para que persistan.
    DATA_DIR = Path(
        os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")
    ) / "PranxHacker"
else:
    DATA_DIR = BASE_DIR / "datos"

IS_WINDOWS = sys.platform.startswith("win")

WINDOW_TITLE = "Pranx Hacker Simulator"

# Botón "Terminal" dentro de la barra de tareas de la página web.
TASKBAR_JS = r"""
(function () {
    var tries = 0;
    function wire() {
        if (typeof QWebChannel === "undefined" || typeof qt === "undefined" ||
                !qt.webChannelTransport) {
            if (tries++ < 60) { setTimeout(wire, 100); }
            return;
        }
        new QWebChannel(qt.webChannelTransport, function (channel) {
            window.pranx = channel.objects.pranx;
            var bar = document.getElementById("taskbar");
            if (!bar || document.getElementById("openTerminalBtn")) { return; }
            var btn = document.createElement("div");
            btn.id = "openTerminalBtn";
            btn.innerHTML = "&gt;_&nbsp;Terminal";
            btn.title = "Abrir o cerrar la terminal (Ctrl+`)";
            btn.addEventListener("click", function () {
                if (window.pranx) { window.pranx.toggleTerminal(); }
            });
            bar.appendChild(btn);
        });
    }
    wire();
})();
"""


class OfflineInterceptor(QWebEngineUrlRequestInterceptor):
    """Bloquea cualquier petición de red: el programa funciona sin Internet."""

    def interceptRequest(self, info):  # noqa: N802 (API de Qt)
        scheme = info.requestUrl().scheme().lower()
        if scheme not in ("file", "data", "blob", "about", "qrc"):
            info.block(True)


class LocalPage(QWebEnginePage):
    """Impide salir de la aplicación al pulsar enlaces externos."""

    def javaScriptConsoleMessage(self, level, message, line_number, source_id):  # noqa: N802
        if os.environ.get("PRANX_DEBUG") == "1":
            print(f"[JS:{level}] {message} ({source_id}:{line_number})", file=sys.stderr)

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):  # noqa: N802
        if nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            if not url.isLocalFile():
                return False
            try:
                target = Path(url.toLocalFile()).resolve()
                target.relative_to(WEB_DIR)
            except (ValueError, OSError):
                return False
            return target.exists()
        return True


class _ConsoleView(QPlainTextEdit):
    """Zona de salida de la consola de Windows (solo lectura, captura teclas)."""

    def __init__(self, console):
        super().__init__(console)
        self._console = console
        self.setUndoRedoEnabled(False)

    def keyPressEvent(self, event):  # noqa: N802
        self._console.handle_key(event)

    def mousePressEvent(self, event):  # noqa: N802
        super().mousePressEvent(event)
        self._console.focus_input()


class WindowsConsole(QWidget):
    """Terminal funcional para Windows basada en cmd.exe.

    No usa xterm ni XEmbed: ejecuta cada orden con ``cmd /C`` y muestra la
    salida en verde sobre negro. Mantiene el directorio actual, historial y
    permite cancelar con Ctrl+C.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("terminalScreen")
        self._cwd = os.environ.get("USERPROFILE") or str(Path.home())
        self._process = None
        self._line = ""
        self._running = False
        self._history = []
        self._history_index = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(0)

        self._view = _ConsoleView(self)
        self._view.setObjectName("terminalOutput")
        self._view.setReadOnly(True)
        self._view.setFrameShape(QFrame.Shape.NoFrame)
        self._view.setMaximumBlockCount(4000)
        self._view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self._view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        font = QFont("Consolas")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(11)
        self._view.setFont(font)
        self._view.setStyleSheet(
            """
            QPlainTextEdit {
                background: #000000;
                color: #00ff00;
                border: 0;
                selection-background-color: #7a0d0d;
                selection-color: #ffffff;
            }
            """
        )
        layout.addWidget(self._view)

        self._banner()

    # -- pintado ---------------------------------------------------------
    def _append(self, text):
        if not text:
            return
        cursor = self._view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text)
        self._view.setTextCursor(cursor)
        self._view.ensureCursorVisible()

    def _prompt(self):
        return f"{self._cwd}> "

    def _banner(self):
        self._append("Pranx Hacker Console \u2014 cmd.exe\r\n")
        self._append(
            "Microsoft Windows [Version 10.0]  \u00b7  sesi\u00f3n local\r\n"
        )
        self._append(
            "Escribe un comando (dir, ipconfig, ping, tree...) "
            "o 'help'. Ctrl+C cancela.\r\n\r\n"
        )
        self._append(self._prompt())

    def _clear_current_line(self):
        if not self._line:
            return
        cursor = self._view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        for _ in range(len(self._line)):
            cursor.deletePreviousChar()
        self._view.setTextCursor(cursor)
        self._line = ""

    def _replace_line(self, text):
        self._clear_current_line()
        self._line = text
        self._append(text)

    # -- teclado ---------------------------------------------------------
    def handle_key(self, event):  # noqa: N802
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)

        if ctrl and key == Qt.Key.Key_C:
            if self._view.textCursor().hasSelection():
                self._view.copy()
                return
            if self._running and self._process is not None:
                self._process.kill()
                self._append("^C\n")
            else:
                self._append("^C\n")
                self._line = ""
                self._append(self._prompt())
            return

        if ctrl and key == Qt.Key.Key_V:
            text = QApplication.clipboard().text().replace("\r", " ").replace("\n", " ")
            self._replace_line(self._line + text)
            return

        if self._running:
            return

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._submit()
            return
        if key == Qt.Key.Key_Backspace:
            if self._line:
                self._line = self._line[:-1]
                cursor = self._view.textCursor()
                cursor.movePosition(QTextCursor.MoveOperation.End)
                cursor.deletePreviousChar()
                self._view.setTextCursor(cursor)
            return
        if key == Qt.Key.Key_Escape:
            self._clear_current_line()
            return
        if key == Qt.Key.Key_Up:
            if self._history:
                self._history_index = max(0, self._history_index - 1)
                self._replace_line(self._history[self._history_index])
            return
        if key == Qt.Key.Key_Down:
            if self._history:
                self._history_index = min(len(self._history), self._history_index + 1)
                if self._history_index >= len(self._history):
                    self._replace_line("")
                else:
                    self._replace_line(self._history[self._history_index])
            return
        if key in (
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
            Qt.Key.Key_Home,
            Qt.Key.Key_End,
            Qt.Key.Key_Tab,
            Qt.Key.Key_Delete,
        ):
            return

        text = event.text()
        if text and text.isprintable():
            self._line += text
            self._append(text)

    # -- ejecución -------------------------------------------------------
    def _submit(self):
        command = self._line
        self._line = ""
        self._append("\n")
        if not command.strip():
            self._append(self._prompt())
            return

        self._history.append(command)
        self._history_index = len(self._history)
        low = command.strip().lower()

        if low in ("cls", "clear"):
            self._view.clear()
            self._banner()
            return
        if low in ("exit", "quit", "salir"):
            self._append("Para cerrar el simulador usa Ctrl+Q o la X de la ventana.\n")
            self._append(self._prompt())
            return
        if low == "help":
            self._append(
                "Comandos \u00fatiles: dir, cd, type, ipconfig, ping, tracert,\n"
                "tree, systeminfo, tasklist, netstat, whoami, hostname, ver, cls.\n"
            )
            self._append(self._prompt())
            return
        if low == "cd" or low.startswith("cd ") or low.startswith("chdir"):
            self._handle_cd(command)
            return

        self._run(command)

    def _handle_cd(self, command):
        parts = command.strip().split(None, 1)
        target = parts[1].strip().strip('"') if len(parts) > 1 else ""
        if target in ("", "."):
            self._append(self._cwd + "\n")
            self._append(self._prompt())
            return
        try:
            if len(target) == 2 and target[1] == ":":
                target += "\\"
            candidate = os.path.abspath(os.path.join(self._cwd, target))
        except (OSError, ValueError):
            candidate = target
        if os.path.isdir(candidate):
            self._cwd = os.path.normpath(candidate)
        else:
            self._append(
                "El sistema no puede encontrar la ruta especificada.\n"
            )
        self._append(self._prompt())

    def _run(self, command):
        self._running = True
        self._process = QProcess(self)
        self._process.setProcessChannelMode(
            QProcess.ProcessChannelMode.MergedChannels
        )
        self._process.setWorkingDirectory(self._cwd)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PROMPT", "")
        self._process.setProcessEnvironment(env)
        self._process.setProgram(os.environ.get("COMSPEC", "cmd.exe"))
        self._process.setArguments(["/D", "/C", command])
        self._process.readyReadStandardOutput.connect(self._read_output)
        self._process.finished.connect(self._on_finished)
        self._process.errorOccurred.connect(self._on_error)
        self._process.start()

    def _read_output(self):
        if self._process is None:
            return
        data = bytes(self._process.readAllStandardOutput())
        if not data:
            return
        self._append(self._decode(data))

    @staticmethod
    def _decode(data):
        for encoding in ("utf-8", "cp850", "cp1252"):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8", "replace")

    def _on_finished(self, *_):
        # Vacía la salida que quede pendiente.
        self._read_output()
        if self._process is not None:
            self._process.deleteLater()
            self._process = None
        self._running = False
        text = self._view.toPlainText()
        if text and not text.endswith("\n"):
            self._append("\n")
        self._append(self._prompt())
        self.focus_input()

    def _on_error(self, _error):
        if self._process is not None:
            self._process.deleteLater()
            self._process = None
        self._running = False
        self._append("\nNo se pudo ejecutar el comando.\n")
        self._append(self._prompt())
        self.focus_input()

    # -- ciclo de vida ---------------------------------------------------
    def start(self):
        self.focus_input()

    def focus_input(self):
        self._view.setFocus(Qt.FocusReason.OtherFocusReason)

    def shutdown(self):
        if self._process is not None:
            try:
                if self._process.state() != QProcess.ProcessState.NotRunning:
                    self._process.kill()
                    self._process.waitForFinished(500)
            except Exception:
                pass
            self._process = None
        self._running = False


class TerminalDock(QDockWidget):
    """Terminal integrada: xterm en Linux y cmd.exe en Windows."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("terminalDock")
        self.setWindowTitle("Terminal")
        self.setAllowedAreas(
            Qt.DockWidgetArea.BottomDockWidgetArea
            | Qt.DockWidgetArea.RightDockWidgetArea
        )
        self.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
            | QDockWidget.DockWidgetFeature.DockWidgetClosable
        )
        self.setMinimumHeight(240)
        self._process = None
        self._console = WindowsConsole(self) if IS_WINDOWS else None
        self._user = getpass.getuser()
        self._host = socket.gethostname()
        shell_name = "cmd" if IS_WINDOWS else "bash"

        # Barra de título propia, a juego con las ventanas del simulador.
        self._title = QWidget(self)
        self._title.setObjectName("terminalTitleBar")
        title_layout = QHBoxLayout(self._title)
        title_layout.setContentsMargins(12, 4, 6, 4)
        title_layout.setSpacing(8)

        self._lamp = QLabel("\u25cf", self._title)
        self._lamp.setObjectName("terminalLamp")
        self._caption = QLabel(
            '<span style="color:#ff3b30">&gt;_</span> TERMINAL', self._title
        )
        self._caption.setObjectName("terminalCaption")
        self._session = QLabel(
            f"{shell_name} \u2014 {self._user}@{self._host}", self._title
        )
        self._session.setObjectName("terminalSession")

        self._close = QPushButton("\u00d7", self._title)
        self._close.setObjectName("terminalClose")
        self._close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close.setFixedSize(26, 22)
        self._close.setToolTip("Ocultar la terminal (la sesión sigue abierta)")
        self._close.clicked.connect(self.hide)

        title_layout.addWidget(self._lamp)
        title_layout.addWidget(self._caption)
        title_layout.addWidget(self._session)
        title_layout.addStretch(1)
        title_layout.addWidget(self._close)
        self.setTitleBarWidget(self._title)

        if IS_WINDOWS:
            self.container = self._console
            self.setWidget(self._console)
        else:
            # Contenedor nativo donde xterm se incrusta mediante XEmbed.
            self.container = QWidget(self)
            self.container.setObjectName("terminalScreen")
            self.container.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
            self.container.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
            self.container.setAutoFillBackground(True)
            palette = self.container.palette()
            palette.setColor(QPalette.ColorRole.Window, QColor("#000000"))
            self.container.setPalette(palette)
            self.container.setMinimumHeight(190)
            self.setWidget(self.container)

        self.setStyleSheet(
            """
            QDockWidget {
                background: #000000;
                color: #00ff00;
                border: 2px solid #00ff00;
                border-top-color: #ff3b30;
                border-bottom: 0;
            }
            #terminalTitleBar {
                background: #000000;
                border-bottom: 1px solid #6e1111;
            }
            #terminalTitleBar QLabel {
                font-family: 'DejaVu Sans Mono', monospace;
            }
            #terminalLamp { color: #ff3b30; font-size: 13px; }
            #terminalCaption {
                color: #00ff00;
                font-size: 13px;
                font-weight: 700;
                letter-spacing: 1px;
            }
            #terminalSession { color: #b8473c; font-size: 11px; }
            #terminalClose {
                background: #000000;
                color: #ff3b30;
                border: 1px solid #ff3b30;
                border-radius: 3px;
                font-family: 'DejaVu Sans Mono', monospace;
                font-size: 15px;
                font-weight: 700;
            }
            #terminalClose:hover { background: #ff3b30; color: #000000; }
            """
        )

    def start(self):
        """Arranca la terminal si no está ya en marcha."""
        if self._console is not None:
            self._console.start()
            self._session.setText(f"cmd \u2014 {self._user}@{self._host}")
            return

        if (
            self._process is not None
            and self._process.state() != QProcess.ProcessState.NotRunning
        ):
            return

        xterm = shutil.which("xterm")
        if not xterm:
            self._session.setText("xterm no encontrado en el sistema")
            return

        self.container.winId()  # fuerza la creación de la ventana X11
        wid = int(self.container.winId())

        self._process = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("TERM", "xterm-256color")
        env.insert("COLORTERM", "truecolor")
        self._process.setProcessEnvironment(env)
        self._process.setProgram(xterm)
        self._process.setArguments(
            [
                "-into", str(wid),
                "-bg", "#000000",
                "-fg", "#00ff00",
                "-cr", "#ff3b30",
                "-fa", "DejaVu Sans Mono",
                "-fs", "11",
                "-b", "0",
                "-bw", "0",
                "-sl", "4000",
                "+sb",
                "-u8",
                "-title", f"Terminal \u2014 {self._user}@{self._host}",
                "-xrm", "XTerm*visualBell:true",
                "-xrm", "XTerm*saveLines:4000",
                "-xrm", "XTerm*highlightColor:#7a0d0d",
                "-xrm", "XTerm*highlightTextColor:#ffffff",
            ]
        )
        self._process.finished.connect(self._on_finished)
        self._process.start()
        if self._process.waitForStarted(3000):
            self._session.setText(f"bash \u2014 {self._user}@{self._host}")
        else:
            self._session.setText("no se pudo iniciar xterm")
            self._process.deleteLater()
            self._process = None

    def _on_finished(self, *_):
        self._session.setText(
            "sesi\u00f3n finalizada \u00b7 abre la terminal de nuevo"
        )
        if self._process is not None:
            self._process.deleteLater()
            self._process = None

    def focus_terminal(self):
        """Da el foco al terminal para poder escribir sin hacer clic."""
        if self._console is not None:
            self._console.focus_input()
            return
        self.container.setFocus(Qt.FocusReason.OtherFocusReason)
        try:
            import ctypes
            import ctypes.util

            lib_name = ctypes.util.find_library("X11")
            if not lib_name:
                return
            x11 = ctypes.cdll.LoadLibrary(lib_name)
            x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            x11.XOpenDisplay.restype = ctypes.c_void_p
            x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            x11.XDefaultRootWindow.restype = ctypes.c_ulong
            x11.XQueryTree.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
                ctypes.POINTER(ctypes.c_uint),
            ]
            x11.XQueryTree.restype = ctypes.c_int
            x11.XSetInputFocus.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_int,
                ctypes.c_ulong,
            ]
            x11.XSetInputFocus.restype = ctypes.c_int
            x11.XFlush.argtypes = [ctypes.c_void_p]
            x11.XFree.argtypes = [ctypes.c_void_p]
            x11.XFree.restype = ctypes.c_int
            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            x11.XCloseDisplay.restype = ctypes.c_int

            dpy = x11.XOpenDisplay(None)
            if not dpy:
                return
            try:
                parent = ctypes.c_ulong(0)
                root = ctypes.c_ulong(0)
                children = ctypes.POINTER(ctypes.c_ulong)()
                count = ctypes.c_uint(0)
                ok = x11.XQueryTree(
                    dpy,
                    ctypes.c_ulong(int(self.container.winId())),
                    ctypes.byref(root),
                    ctypes.byref(parent),
                    ctypes.byref(children),
                    ctypes.byref(count),
                )
                if ok and count.value:
                    x11.XSetInputFocus(dpy, children[0], 2, 0)
                if children:
                    x11.XFree(children)
                x11.XFlush(dpy)
            finally:
                x11.XCloseDisplay(dpy)
        except Exception:
            pass

    def shutdown(self):
        """Cierra la sesión de terminal al salir de la aplicación."""
        if self._console is not None:
            self._console.shutdown()
            return
        if self._process is None:
            return
        try:
            if self._process.state() != QProcess.ProcessState.NotRunning:
                self._process.terminate()
                if not self._process.waitForFinished(800):
                    self._process.kill()
                    self._process.waitForFinished(500)
        except Exception:
            pass
        self._process = None


class WebBridge(QObject):
    """Puente entre el botón web de la barra de tareas y la terminal Qt."""

    def __init__(self, main_window):
        super().__init__(main_window)
        self._main_window = main_window

    @pyqtSlot()
    def toggleTerminal(self):  # noqa: N802 (nombre visible desde JavaScript)
        self._main_window.toggle_terminal()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        if ICON.exists():
            self.setWindowIcon(QIcon(str(ICON)))
        self.setMinimumSize(900, 600)
        self._fullscreen_from_page = False

        # Perfil de Chromium con sus datos dentro de esta misma carpeta.
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        (DATA_DIR / "cache").mkdir(parents=True, exist_ok=True)
        self.profile = QWebEngineProfile.defaultProfile()
        self.profile.setPersistentStoragePath(str(DATA_DIR))
        self.profile.setCachePath(str(DATA_DIR / "cache"))
        self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies
        )
        self._interceptor = OfflineInterceptor(self)
        self.profile.setUrlRequestInterceptor(self._interceptor)

        self.view = QWebEngineView(self)
        self.page = LocalPage(self.profile, self.view)
        self.view.setPage(self.page)
        self.setCentralWidget(self.view)

        settings = self.view.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True
        )
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False
        )
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.ScrollAnimatorEnabled, True)

        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.view.page().setBackgroundColor(QColor("#000000"))
        self.page.fullScreenRequested.connect(self._handle_fullscreen_request)

        # Canal para que el botón "Terminal" de la web controle el panel Qt.
        self.channel = QWebChannel(self.page)
        self.bridge = WebBridge(self)
        self.channel.registerObject("pranx", self.bridge)
        self.page.setWebChannel(self.channel)

        # Panel de terminal, oculto hasta que se pida.
        self.terminal = TerminalDock(self)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.terminal)
        self.terminal.hide()

        self._loaded_once = False
        self.view.loadFinished.connect(self._on_load_finished)
        self.view.load(QUrl.fromLocalFile(str(INDEX)))

        # Atajos globales (funcionan aunque el foco esté dentro de la web).
        for sequence, slot in (
            ("F11", self.toggle_fullscreen),
            ("Ctrl+`", self.toggle_terminal),
            ("Ctrl+Q", self.close),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
            shortcut.activated.connect(slot)

    def _on_load_finished(self, ok: bool):
        if ok:
            self._loaded_once = True
            # Añade el botón Terminal a la barra de tareas de la página.
            self.page.runJavaScript(TASKBAR_JS)
            return
        if not self._loaded_once:
            QMessageBox.critical(
                self,
                WINDOW_TITLE,
                "No se pudo cargar el simulador.\n\n"
                f"Comprueba que existe este archivo:\n{INDEX}",
            )

    def toggle_terminal(self):
        if self.terminal.isVisible():
            self.terminal.hide()
            return
        self.terminal.show()
        height = max(280, min(420, self.height() // 3))
        self.resizeDocks(
            [self.terminal], [height], Qt.Orientation.Vertical
        )
        self.terminal.start()
        QTimer.singleShot(250, self.terminal.focus_terminal)

    def _handle_fullscreen_request(self, request):
        request.accept()
        if request.toggleOn():
            self._fullscreen_from_page = True
            self.showFullScreen()
        else:
            self._fullscreen_from_page = False
            self.showNormal()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def closeEvent(self, event):  # noqa: N802
        # Cierra la terminal y la vista antes de destruir la ventana.
        try:
            self.terminal.shutdown()
        except Exception:
            pass
        try:
            self.view.stop()
            self.view.setPage(None)
        except Exception:
            pass
        super().closeEvent(event)


def main() -> int:
    QApplication.setApplicationName("Pranx Hacker")
    QApplication.setApplicationDisplayName(WINDOW_TITLE)
    QApplication.setOrganizationName("Pranx Clone")

    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(str(ICON)) if ICON.exists() else QIcon())

    if not INDEX.exists():
        QMessageBox.critical(
            None,
            WINDOW_TITLE,
            f"No se encuentra el simulador:\n{INDEX}\n\n"
            "La carpeta 'web' debe estar junto a PranxHacker.py.",
        )
        return 1

    window = MainWindow()
    screen = app.primaryScreen()
    if screen is not None:
        available = screen.availableGeometry()
        width = min(1400, int(available.width() * 0.94))
        height = min(900, int(available.height() * 0.94))
        window.resize(QSize(max(900, width), max(600, height)))
        window.move(
            available.x() + (available.width() - window.width()) // 2,
            available.y() + (available.height() - window.height()) // 2,
        )
    else:
        window.resize(1280, 800)

    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
