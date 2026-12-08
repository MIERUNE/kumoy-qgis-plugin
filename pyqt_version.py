"""Qt5/Qt6 compatibility layer"""

from qgis.PyQt.QtCore import (
    QT_VERSION_STR,
    QBuffer,
    QEvent,
    QEventLoop,
    QIODevice,
    QLocale,
    Qt,
)
from qgis.PyQt.QtGui import QImage, QPainter, QRegion, QTextCursor
from qgis.PyQt.QtNetwork import QHttpMultiPart, QNetworkReply, QNetworkRequest
from qgis.PyQt.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLineEdit,
    QListView,
    QMessageBox,
    QSizePolicy,
)

QT_VERSION_INT = int(QT_VERSION_STR.split(".")[0])
"""Qt major version as integer"""

QT_USER_ROLE = Qt.UserRole if QT_VERSION_INT <= 5 else Qt.ItemDataRole.UserRole
"""Qt user role constant
Qt5: Qt.UserRole
Qt6: Qt.ItemDataRole.UserRole
"""

QT_DIALOG_BUTTON_OK = (
    QDialogButtonBox.Ok if QT_VERSION_INT <= 5 else QDialogButtonBox.StandardButton.Ok
)
"""OK button constant
Qt5: QDialogButtonBox.Ok
Qt6: QDialogButtonBox.StandardButton.Ok
"""

QT_DIALOG_BUTTON_CANCEL = (
    QDialogButtonBox.Cancel
    if QT_VERSION_INT <= 5
    else QDialogButtonBox.StandardButton.Cancel
)
"""Cancel button constant
Qt5: QDialogButtonBox.Cancel
Qt6: QDialogButtonBox.StandardButton.Cancel
"""

Q_MESSAGEBOX_STD_BUTTON = (
    QMessageBox.StandardButton if QT_VERSION_INT > 5 else QMessageBox
)
"""Qt message box standard button class
Qt5: QMessageBox
Qt6: QMessageBox.StandardButton
"""

QT_ALIGN = Qt if QT_VERSION_INT <= 5 else Qt.AlignmentFlag
"""Qt alignment flags
Qt5: Qt.AlignRight, etc.
Qt6: Qt.AlignmentFlag.AlignRight, etc.
"""

QT_CUSTOM_CONTEXT_MENU = (
    Qt.CustomContextMenu
    if QT_VERSION_INT <= 5
    else Qt.ContextMenuPolicy.CustomContextMenu
)
"""Qt custom context menu policy
Qt5: Qt.CustomContextMenu
Qt6: Qt.ContextMenuPolicy.CustomContextMenu
"""

QT_PEN_STYLE = Qt if QT_VERSION_INT <= 5 else Qt.PenStyle
"""Qt pen style
Qt5: Qt.NoPen, Qt.SolidLine, etc.
Qt6: Qt.PenStyle.NoPen, Qt.PenStyle.SolidLine, etc.
"""

QT_PEN_CAP_STYLE = Qt if QT_VERSION_INT <= 5 else Qt.PenCapStyle
"""Qt pen cap style
Qt5: Qt.RoundCap, etc.
Qt6: Qt.PenCapStyle.RoundCap, etc.
"""

QT_PEN_JOIN_STYLE = Qt if QT_VERSION_INT <= 5 else Qt.PenJoinStyle
"""Qt pen join style
Qt5: Qt.RoundJoin, etc.
Qt6: Qt.PenJoinStyle.RoundJoin, etc.
"""

QT_TEXT_FORMAT_PLAIN = Qt.PlainText if QT_VERSION_INT <= 5 else Qt.TextFormat.PlainText
"""Qt text format plain text
Qt5: Qt.PlainText
Qt6: Qt.TextFormat.PlainText
"""

QT_TEXT_FORMAT_RICH = Qt.RichText if QT_VERSION_INT <= 5 else Qt.TextFormat.RichText
"""Qt text format rich text
Qt5: Qt.RichText
Qt6: Qt.TextFormat.RichText
"""

QT_TEXT_INTERACTION = Qt if QT_VERSION_INT <= 5 else Qt.TextInteractionFlag
"""Qt text interaction flags
Qt5: Qt.TextBrowserInteraction, Qt.TextSelectableByMouse, etc.
Qt6: Qt.TextInteractionFlag.TextBrowserInteraction, etc.
"""

QT_CURSOR_SHAPE = Qt if QT_VERSION_INT <= 5 else Qt.CursorShape
"""Qt cursor shapes
Qt5: Qt.PointingHandCursor, Qt.ArrowCursor, etc.
Qt6: Qt.CursorShape.PointingHandCursor, etc.
"""

QT_APPLICATION_MODAL = (
    Qt.ApplicationModal if QT_VERSION_INT <= 5 else Qt.WindowModality.ApplicationModal
)
"""Qt application modal flag
Qt5: Qt.ApplicationModal
Qt6: Qt.WindowModality.ApplicationModal
"""

QT_TEXT_ELIDE_MODE = Qt if QT_VERSION_INT <= 5 else Qt.TextElideMode
"""Qt text elide mode
Qt5: Qt.ElideLeft, Qt.ElideMiddle, Qt.ElideRight, Qt.ElideNone
Qt6: Qt.TextElideMode.ElideMiddle, etc.
"""

QT_ASPECT_RATIO_MODE = Qt if QT_VERSION_INT <= 5 else Qt.AspectRatioMode
"""Qt aspect ratio mode
Qt5: Qt.KeepAspectRatio, Qt.KeepAspectRatioByExpanding, etc.
Qt6: Qt.AspectRatioMode.KeepAspectRatio, etc.
"""

QT_TRANSFORMATION_MODE = Qt if QT_VERSION_INT <= 5 else Qt.TransformationMode
"""Qt transformation mode
Qt5: Qt.SmoothTransformation, Qt.FastTransformation
Qt6: Qt.TransformationMode.SmoothTransformation, etc.
"""

Q_BUFFER_OPEN_MODE = QBuffer if QT_VERSION_INT <= 5 else QBuffer.OpenModeFlag
"""QBuffer open mode
Qt5: QBuffer.ReadOnly, QBuffer.WriteOnly, etc.
Qt6: QBuffer.OpenModeFlag.ReadOnly, etc.
"""

Q_IODEVICE_OPEN_MODE = QIODevice if QT_VERSION_INT <= 5 else QIODevice.OpenModeFlag
"""QIODevice open mode (QFile/QBuffer 共通)
Qt5: QIODevice.ReadOnly, etc.
Qt6: QIODevice.OpenModeFlag.ReadOnly, etc.
"""

Q_PAINTER_RENDER_HINT = QPainter if QT_VERSION_INT <= 5 else QPainter.RenderHint
"""QPainter render hints
Qt5: QPainter.Antialiasing, QPainter.TextAntialiasing, etc.
Qt6: QPainter.RenderHint.Antialiasing, etc.
"""

Q_HTTP_MULTIPART_CONTENT_TYPE = (
    QHttpMultiPart if QT_VERSION_INT <= 5 else QHttpMultiPart.ContentType
)
"""QHttpMultiPart content type
Qt5: QHttpMultiPart.FormDataType, QHttpMultiPart.RelatedType, etc.
Qt6: QHttpMultiPart.ContentType.FormDataType, etc.
"""

Q_NETWORK_REPLY_ERROR = (
    QNetworkReply if QT_VERSION_INT <= 5 else QNetworkReply.NetworkError
)
"""QNetworkReply error codes
Qt5: QNetworkReply.NoError, etc.
Qt6: QNetworkReply.NetworkError.NoError, etc.
"""

Q_NETWORK_REQUEST_HEADER = (
    QNetworkRequest if QT_VERSION_INT <= 5 else QNetworkRequest.KnownHeaders
)
"""Qt network request header type
Qt5: QNetworkRequest.ContentTypeHeader, etc.
Qt6: QNetworkRequest.KnownHeaders.ContentTypeHeader, etc.
"""

Q_NETWORK_REQUEST_ATTRIBUTE = (
    QNetworkRequest if QT_VERSION_INT <= 5 else QNetworkRequest.Attribute
)
"""Qt network request attribute type
Qt5: QNetworkRequest.HttpStatusCodeAttribute, etc.
Qt6: QNetworkRequest.Attribute.HttpStatusCodeAttribute, etc.
"""

Q_REGION_TYPE = QRegion if QT_VERSION_INT <= 5 else QRegion.RegionType
"""Qt region type
Qt5: QRegion.Ellipse, etc.
Qt6: QRegion.RegionType.Ellipse, etc.
"""

Q_SIZE_POLICY = QSizePolicy if QT_VERSION_INT <= 5 else QSizePolicy.Policy
"""Qt size policy
Qt5: QSizePolicy.Fixed, etc.
Qt6: QSizePolicy.Policy.Fixed, etc.
"""

QT_NO_ITEM_FLAGS = Qt.NoItemFlags if QT_VERSION_INT <= 5 else Qt.ItemFlag.NoItemFlags
"""Qt item flag: no flags
Qt5: Qt.NoItemFlags
Qt6: Qt.ItemFlag.NoItemFlags
"""

QT_LINEEDIT_ACTION_POSITION = (
    QLineEdit if QT_VERSION_INT <= 5 else QLineEdit.ActionPosition
)
"""QLineEdit action position
Qt5: QLineEdit.LeadingPosition, QLineEdit.TrailingPosition
Qt6: QLineEdit.ActionPosition.LeadingPosition, QLineEdit.ActionPosition.TrailingPosition
"""

QT_TEXTCURSOR_MOVE_OPERATION = (
    QTextCursor if QT_VERSION_INT <= 5 else QTextCursor.MoveOperation
)
"""QTextCursor move operation
Qt5: QTextCursor.End, QTextCursor.Start, etc.
Qt6: QTextCursor.MoveOperation.End, QTextCursor.MoveOperation.Start, etc.
"""

QT_EVENT_TYPE = QEvent if QT_VERSION_INT <= 5 else QEvent.Type
"""QEvent type
Qt5: QEvent.ActivationChange, etc.
Qt6: QEvent.Type.ActivationChange, etc.
"""

QDIALOG_CODE = QDialog if QT_VERSION_INT <= 5 else QDialog.DialogCode
"""QDialog code class
Qt5: QDialog.Accepted, QDialog.Rejected
Qt6: QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected
"""

Q_LIST_VIEW_RESIZE_MODE = QListView if QT_VERSION_INT <= 5 else QListView.ResizeMode
"""QListView resize mode
Qt5: QListView.Adjust, QListView.Fixed, etc.
Qt6: QListView.ResizeMode.Adjust, QListView.ResizeMode.Fixed, etc.
"""

Q_IMAGE_FORMAT = QImage if QT_VERSION_INT <= 5 else QImage.Format
"""QImage format enum
Qt5: QImage.Format_ARGB32, etc.
Qt6: QImage.Format.Format_ARGB32, etc.
"""

Q_LOCALE_DATA_SIZE_TRADITIONAL = (
    QLocale.DataSizeTraditionalFormat
    if QT_VERSION_INT <= 5
    else QLocale.DataSizeFormat.DataSizeTraditionalFormat
)
"""QLocale data size format: traditional units (kB, MB) with a 1024 divisor
Qt5: QLocale.DataSizeTraditionalFormat
Qt6: QLocale.DataSizeFormat.DataSizeTraditionalFormat
"""


def exec_dialog(dialog: QDialog):
    """Execute a modal dialog and return the result.

    Handles differences between Qt5 and Qt6.
    Qt5: dialog.exec_()
    Qt6: dialog.exec()
    """
    if QT_VERSION_INT <= 5:
        return dialog.exec_()
    else:
        return dialog.exec()


def exec_menu(menu, position):
    """Execute a QMenu at a given position.
    Qt5: menu.exec_(position)
    Qt6: menu.exec(position)
    """
    if QT_VERSION_INT <= 5:
        return menu.exec_(position)
    else:
        return menu.exec(position)


Q_EVENT_LOOP_FLAG = QEventLoop if QT_VERSION_INT <= 5 else QEventLoop.ProcessEventsFlag
"""QEventLoop process events flags
Qt5: QEventLoop.ExcludeUserInputEvents, etc.
Qt6: QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, etc.
"""


def exec_event_loop(loop, flags=Q_EVENT_LOOP_FLAG.AllEvents):
    """Execute a QEventLoop.
    Qt5: loop.exec_(flags)
    Qt6: loop.exec(flags)
    """
    if QT_VERSION_INT <= 5:
        return loop.exec_(flags)
    else:
        return loop.exec(flags)
