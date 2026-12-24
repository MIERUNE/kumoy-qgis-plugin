"""添付画像のアップロード・取得と、QGIS 標準の Attachment ウィジェットへの接続。

フォームとプレビューは QGIS 標準の Attachment（External Resource）ウィジェットに
任せ、ここでは保存先（``QgsExternalStorage``）だけを実装する。設計は
kumoy-services の docs/attachment-adr.md。

ウィジェットはファイルを選んだ時点で（レイヤーの編集を確定する前に）``store`` を
呼ぶ。ここではアップロードせず、手元の一時フォルダに写して（``stage``）、そのパスを
属性値にする。アップロードするのは編集を保存するとき（``upload``。プロバイダが呼ぶ）。
編集を破棄しても、サーバーには何も残らない。
"""

import os
import re
import shutil
import uuid
from typing import Any

from qgis.core import (
    Qgis,
    QgsBlockingNetworkRequest,
    QgsExternalStorage,
    QgsExternalStorageFetchedContent,
    QgsExternalStorageStoredContent,
    QgsProcessingUtils,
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

# File name of a staged image. The random part keeps a path that comes from
# somewhere else (e.g. a feature pasted from another layer) from being uploaded
_STAGED_NAME_PATTERN = re.compile(r"kumoy-attachment-[0-9a-f]{32}\.(jpg|png|webp)")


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
    # ponytail: QGIS freezes until every photo is uploaded, like the rest of the
    # commit does. Show the progress if saving many photos becomes common.
    request = QNetworkRequest(QUrl(url))
    request.setHeader(Q_NETWORK_REQUEST_HEADER.ContentTypeHeader, content_type)
    blocking_request = QgsBlockingNetworkRequest()
    if blocking_request.put(request, data) != QgsBlockingNetworkRequest.NoError:
        raise Exception(f"Upload failed: {blocking_request.errorMessage()}")


def stage(file_path: str) -> str:
    """選ばれた画像を一時フォルダに写し、保存されるまで属性値にするパスを返す。

    元のファイルを直接使わないのは、保存する前に消されたり（SDカードを抜くなど）
    書き換えられたりするため。一時フォルダは QGIS の終了時に消える（保存していない
    編集も、そこで失われる）。

    Raises:
        ValueError: 対応していない形式・大きすぎるファイル。
    """
    reader = QImageReader(file_path)
    # The extension decides how the server serves the file, so trust the
    # content rather than the file name
    reader.setDecideFormatFromContent(True)
    ext = _EXTENSIONS.get(bytes(reader.format()).decode())
    if ext is None:
        raise ValueError(i18n.tr("Only JPEG, PNG and WebP images can be attached."))

    if os.path.getsize(file_path) > constants.MAX_ATTACHMENT_BYTES:
        raise ValueError(
            i18n.tr("The image is too large. The maximum size is {} MB.").format(
                constants.MAX_ATTACHMENT_BYTES // (1024 * 1024)
            )
        )

    staged_path = os.path.join(
        QgsProcessingUtils.tempFolder(), f"kumoy-attachment-{uuid.uuid4().hex}.{ext}"
    )
    shutil.copyfile(file_path, staged_path)
    return staged_path


def is_staged(value: Any) -> bool:
    """まだアップロードしていない画像（``stage`` が返した値）かどうか。"""
    return isinstance(value, str) and bool(
        _STAGED_NAME_PATTERN.fullmatch(os.path.basename(value))
    )


def upload(staged_path: str, vector_id: str) -> str:
    """``stage`` した画像をアップロードし、添付カラムに書き込む属性値を返す。

    Raises:
        Exception: API・アップロードの失敗。
    """
    reader = QImageReader(staged_path)
    reader.setDecideFormatFromContent(True)
    thumbnail = make_thumbnail(reader)
    with open(staged_path, "rb") as f:
        original = f.read()

    issued = api.attachment.create_attachment(
        vector_id, os.path.splitext(staged_path)[1][1:], len(original), len(thumbnail)
    )
    _put(issued.upload_url, original, issued.content_type)
    _put(issued.thumbnail_upload_url, thumbnail, issued.thumbnail_content_type)

    # The form displays the value again right after saving; without this the
    # file just uploaded would be downloaded
    shutil.copyfile(staged_path, local_cache.attachment.get_cache_path(issued.value))
    return issued.value


def fetch(value: str) -> str:
    """属性値が指す原本のローカルパスを返す。ローカルに無ければダウンロードする。

    保存前の画像は ``stage`` した場所にあるので、そのまま返す。

    Raises:
        ValueError: 添付の値でない場合。
        Exception: API の失敗。
    """
    if is_staged(value):
        return value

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
    def __init__(self, file_path: str):
        super().__init__()
        self._file_path = file_path
        self._value = ""

    def url(self) -> str:
        # Becomes the attribute value
        return self._value

    def store(self) -> None:
        try:
            self._value = stage(self._file_path)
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
        return _StoredContent(filePath)

    def doFetch(self, url: str, authCfg: str = ""):
        # url is the raw attribute value
        return _FetchedContent(url)
