"""Download raster COGs into the local cache.

The transfer functions block and belong in a worker thread (kumoy.tasks):
they wait on a local QEventLoop, which on the main thread would re-enter the
UI.
"""

from typing import Optional

from qgis.core import QgsNetworkAccessManager
from qgis.PyQt.QtCore import QFile, QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest

from ..pyqt_version import Q_IODEVICE_OPEN_MODE, Q_NETWORK_REQUEST_ATTRIBUTE
from . import api, local_cache
from .tasks import Canceled
from .upload.presigned import (
    IsCanceledCallback,
    ProgressCallback,
    raise_for_status,
    wait_for_reply,
)


def download_to_file(
    url: str,
    dest_path: str,
    progress_callback: Optional[ProgressCallback] = None,
    is_canceled: Optional[IsCanceledCallback] = None,
) -> None:
    """Stream `url` into `dest_path` (worker thread).

    Written as it arrives, so multi-GB files never sit in memory (Qt5's
    QByteArray tops out at 2 GB). On failure or cancel (`Canceled`) the file
    is removed.
    """
    out = QFile(dest_path)
    if not out.open(Q_IODEVICE_OPEN_MODE.WriteOnly):
        raise OSError(f"Cannot write {dest_path}: {out.errorString()}")

    request = QNetworkRequest(QUrl(url))
    # Keep gigabytes out of QGIS's network disk cache; the URL is single-use
    request.setAttribute(Q_NETWORK_REQUEST_ATTRIBUTE.CacheSaveControlAttribute, False)
    reply = QgsNetworkAccessManager.instance().get(request)
    write_failed = []

    def write() -> None:
        # A short write (disk full) must not end up as a truncated cache file
        data = reply.readAll()
        if out.write(data) != len(data):
            write_failed.append(out.errorString())
            reply.abort()

    reply.readyRead.connect(write)
    try:
        canceled = wait_for_reply(
            reply, reply.downloadProgress, progress_callback, is_canceled
        )
        write()
        out.close()
        if canceled:
            raise Canceled()
        if write_failed:
            raise OSError(f"Cannot write {dest_path}: {write_failed[0]}")
        raise_for_status(reply, "Download")
    except BaseException:
        out.close()
        QFile.remove(dest_path)
        raise
    finally:
        reply.deleteLater()


def download_raster(
    raster_id: str,
    progress_callback: Optional[ProgressCallback] = None,
    is_canceled: Optional[IsCanceledCallback] = None,
) -> str:
    """Download the raster's COG into the cache unless there; return its path.

    Worker thread only. A partial file never becomes the cache entry.
    """
    if local_cache.raster.is_cached(raster_id):
        return local_cache.raster.get_cache_path(raster_id)
    url = api.raster.get_download_url(raster_id)
    part_path = local_cache.raster.new_part_path(raster_id)
    download_to_file(url, part_path, progress_callback, is_canceled)
    return local_cache.raster.commit(raster_id, part_path)
