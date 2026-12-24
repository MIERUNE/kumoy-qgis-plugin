"""添付画像のアップロード・取得と、QGIS 標準の Attachment ウィジェットへの接続。

フォームとプレビューは QGIS 標準の Attachment（External Resource）ウィジェットに
任せ、ここでは保存先（``QgsExternalStorage``）だけを実装する。設計は
kumoy-services の docs/attachment-adr.md。

ウィジェットはファイルを選んだ時点で（レイヤーの編集を確定する前に）``store`` を
呼ぶ。この時点では添付はどの地物にも属さず、返した値が属性として保存されたときに
サーバーが地物へ結び付ける。
"""

import os
import shutil

from qgis.core import (
    Qgis,
    QgsBlockingNetworkRequest,
    QgsExternalStorage,
    QgsExternalStorageFetchedContent,
    QgsExternalStorageStoredContent,
)
from qgis.PyQt.QtCore import QBuffer, Qt, QUrl
from qgis.PyQt.QtGui import QImage, QImageReader, QPainter
from qgis.PyQt.QtNetwork import QNetworkRequest

from .. import i18n
from ..pyqt_version import Q_IODEVICE_OPEN_MODE, Q_NETWORK_REQUEST_HEADER
from . import api, constants, local_cache
from .api.error import format_api_error

# サーバーが受け付ける形式。キーは QImageReader が判定した形式名、値は拡張子
_EXTENSIONS = {"jpeg": "jpg", "png": "png", "webp": "webp"}

_THUMBNAIL_MAX_SIDE = 512


def make_thumbnail(reader: QImageReader) -> bytes:
    """長辺 512px 以内の JPEG を作る（小さい画像は拡大しない）。

    Raises:
        ValueError: 画像として読めない場合。
    """
    size = reader.size()
    if max(size.width(), size.height()) > _THUMBNAIL_MAX_SIDE:
        # Decode at the reduced size: a 50MP photo would otherwise need ~200MB
        reader.setScaledSize(
            size.scaled(
                _THUMBNAIL_MAX_SIDE,
                _THUMBNAIL_MAX_SIDE,
                Qt.AspectRatioMode.KeepAspectRatio,
            )
        )
    # Phone photos are stored sideways with an EXIF orientation
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError(reader.errorString())

    # JPEG has no alpha channel; without this, transparent areas turn black
    flattened = QImage(image.size(), QImage.Format.Format_RGB32)
    flattened.fill(Qt.GlobalColor.white)
    painter = QPainter(flattened)
    painter.drawImage(0, 0, image)
    painter.end()

    buffer = QBuffer()
    buffer.open(Q_IODEVICE_OPEN_MODE.WriteOnly)
    flattened.save(buffer, "JPEG", 80)
    return bytes(buffer.data())


def _put(url: str, data: bytes, content_type: str) -> None:
    # Must not run an event loop: if the form is closed while waiting, QGIS's
    # widget is freed and crashes as soon as the upload reports its result.
    # ponytail: QGIS freezes during the upload (20MB at most). A QgsTask avoids
    # that, but has to detect that the widget is gone before emitting.
    request = QNetworkRequest(QUrl(url))
    request.setHeader(Q_NETWORK_REQUEST_HEADER.ContentTypeHeader, content_type)
    blocking_request = QgsBlockingNetworkRequest()
    if blocking_request.put(request, data) != QgsBlockingNetworkRequest.NoError:
        raise Exception(f"Upload failed: {blocking_request.errorMessage()}")


def upload(file_path: str, vector_id: str) -> str:
    """画像をアップロードし、添付カラムに書き込む属性値を返す。

    Raises:
        ValueError: 対応していない形式・大きすぎるファイル。
        Exception: API・アップロードの失敗。
    """
    reader = QImageReader(file_path)
    # The extension decides how the server serves the file, so trust the
    # content rather than the file name
    reader.setDecideFormatFromContent(True)
    ext = _EXTENSIONS.get(bytes(reader.format()).decode())
    if ext is None:
        raise ValueError(i18n.tr("Only JPEG, PNG and WebP images can be attached."))

    size = os.path.getsize(file_path)
    if size > constants.MAX_ATTACHMENT_BYTES:
        raise ValueError(
            i18n.tr("The image is too large. The maximum size is {} MB.").format(
                constants.MAX_ATTACHMENT_BYTES // (1024 * 1024)
            )
        )

    thumbnail = make_thumbnail(reader)

    issued = api.attachment.create_attachment(vector_id, ext, size, len(thumbnail))
    with open(file_path, "rb") as f:
        _put(issued.upload_url, f.read(), issued.content_type)
    _put(issued.thumbnail_upload_url, thumbnail, issued.thumbnail_content_type)

    # The widget displays the value right after storing it; without this the
    # file just uploaded would be downloaded again
    shutil.copyfile(file_path, local_cache.attachment.get_cache_path(issued.value))
    return issued.value


def fetch(value: str) -> str:
    """属性値が指す原本のローカルパスを返す。ローカルに無ければダウンロードする。

    Raises:
        ValueError: 添付の値でない場合。
        Exception: API の失敗。
    """
    cache_path = local_cache.attachment.get_cache_path(value)
    if not os.path.exists(cache_path):
        data = api.attachment.get_attachment(value.split(".")[0])
        # Never leave a truncated file where a complete one is expected
        part_path = f"{cache_path}.part"
        with open(part_path, "wb") as f:
            f.write(data)
        os.replace(part_path, cache_path)
    return cache_path


class _StoredContent(QgsExternalStorageStoredContent):
    def __init__(self, file_path: str, vector_id: str):
        super().__init__()
        self._file_path = file_path
        self._vector_id = vector_id
        self._value = ""

    def url(self) -> str:
        # Becomes the attribute value
        return self._value

    def store(self) -> None:
        try:
            self._value = upload(self._file_path, self._vector_id)
        except Exception as e:
            self.reportError(format_api_error(e))
            return
        self.setStatus(Qgis.ContentStatus.Finished)
        self.stored.emit()


class _FetchedContent(QgsExternalStorageFetchedContent):
    def __init__(self, value: str):
        super().__init__()
        self._value = value
        self._file_path = ""

    def filePath(self) -> str:
        return self._file_path

    def fetch(self) -> None:
        try:
            self._file_path = fetch(self._value)
        except Exception as e:
            self.reportError(format_api_error(e))
            return
        self.setStatus(Qgis.ContentStatus.Finished)
        self.fetched.emit()


class KumoyAttachmentStorage(QgsExternalStorage):
    """Kumoy をファイルの保存先とする、Attachment ウィジェット用のストレージ。

    ``store()`` / ``fetch()`` を Python から直接呼ばないこと。戻り値の変換で sip が
    元の Python オブジェクトを無効化する。呼ぶのはウィジェット（C++）だけにする。
    """

    def type(self) -> str:
        return constants.ATTACHMENT_STORAGE_TYPE

    def displayName(self) -> str:
        return constants.PLUGIN_NAME

    def doStore(self, filePath: str, url: str, authCfg: str = ""):
        # url is the "StorageUrl" of the widget config
        return _StoredContent(filePath, url)

    def doFetch(self, url: str, authCfg: str = ""):
        # url is the raw attribute value
        return _FetchedContent(url)
