"""添付カラム（画像）のアップロード・取得と、Attachment ウィジェットへの接続。

ストレージ（QgsExternalStorage）は標準ウィジェット経由で駆動する。Python から
store() / fetch() を直接呼ぶと sip が元の Python オブジェクトを無効化するため、
ウィジェット（C++）が呼ぶ本番と同じ経路でしか検証できない。
"""

import gc
import os
import types
from pathlib import Path
from typing import Any, Iterator, List

import pytest
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsUnsetAttributeValue,
    QgsVectorLayer,
)
from qgis.gui import QgsExternalResourceWidget, QgsGui
from qgis.PyQt.QtCore import QMimeData, QPointF, Qt, QUrl, QVariant
from qgis.PyQt.QtGui import QDropEvent, QImage, QImageReader
from qgis.PyQt.QtWidgets import QWidget

VALUE = "0198c0de-0000-7000-8000-000000000001.png"


def _save_image(path: Path, width: int, height: int, fmt: str = "PNG") -> str:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    assert image.save(str(path), fmt)
    return str(path)


def _pump(app: QgsApplication) -> None:
    # Contents are created in Python and owned by the widget; collecting
    # garbage here proves they survive without an extra Python reference
    for _ in range(20):
        gc.collect()
        app.processEvents()


@pytest.fixture
def attachment(qgis_plugin_path: None, tmp_path: Path, monkeypatch: Any):
    """API・アップロードを差し替え、呼び出しを記録する。"""
    from plugin_dir.kumoy import api, attachment
    from plugin_dir.kumoy.local_cache import attachment as cache
    from plugin_dir.kumoy.upload import presigned

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(cache, "_get_cache_dir", lambda: str(cache_dir))

    calls: List[tuple] = []

    def create_attachment(vector_id, column, ext, size, thumbnail_size):
        calls.append(("create", vector_id, column, ext, size, thumbnail_size))
        return api.attachment.AttachmentUpload(
            value=VALUE,
            upload_url="https://s3.test/original",
            content_type="image/png",
            thumbnail_upload_url="https://s3.test/thumbnail",
            thumbnail_content_type="image/jpeg",
        )

    def get_attachment(attachment_id):
        calls.append(("get", attachment_id))
        return b"downloaded"

    monkeypatch.setattr(api.attachment, "create_attachment", create_attachment)
    monkeypatch.setattr(api.attachment, "get_attachment", get_attachment)
    monkeypatch.setattr(
        presigned,
        "upload_file_to_presigned_put",
        lambda url, file_path, content_type: calls.append(
            ("put_file", url, file_path, content_type)
        ),
    )
    monkeypatch.setattr(
        presigned,
        "upload_bytes_to_presigned_put",
        lambda url, data, content_type: calls.append(
            ("put_bytes", url, len(data), content_type)
        ),
    )
    return types.SimpleNamespace(module=attachment, calls=calls, cache_dir=cache_dir)


@pytest.fixture
def registered_storage(qgis_plugin_path: None) -> Iterator[None]:
    from plugin_dir.kumoy.attachment import KumoyAttachmentStorage

    storage = KumoyAttachmentStorage()
    registry = QgsApplication.externalStorageRegistry()
    registry.registerExternalStorage(storage)
    QgsGui.editorWidgetRegistry().initEditors()
    yield
    registry.unregisterExternalStorage(storage)


class TestThumbnail:
    def test_large_image_is_reduced_to_jpeg(self, attachment, tmp_path):
        path = _save_image(tmp_path / "big.png", 2000, 1000)

        thumbnail = QImage.fromData(
            attachment.module.make_thumbnail(QImageReader(path))
        )

        assert (thumbnail.width(), thumbnail.height()) == (512, 256)
        # JPEG has no alpha: transparent must become white, not black
        assert thumbnail.pixelColor(10, 10).lightness() > 250

    def test_small_image_is_not_enlarged(self, attachment, tmp_path):
        path = _save_image(tmp_path / "small.png", 40, 30)

        thumbnail = QImage.fromData(
            attachment.module.make_thumbnail(QImageReader(path))
        )

        assert (thumbnail.width(), thumbnail.height()) == (40, 30)


class TestUpload:
    def test_extension_follows_content_not_file_name(self, attachment, tmp_path):
        # PNG bytes under a .jpg name: the server serves by extension
        path = _save_image(tmp_path / "photo.jpg", 40, 30, "PNG")

        assert attachment.module.upload(path, "vec-1", "photo") == VALUE

        create = attachment.calls[0]
        assert create[:4] == ("create", "vec-1", "photo", "png")
        assert create[4] == os.path.getsize(path)
        assert [c[0] for c in attachment.calls] == ["create", "put_file", "put_bytes"]
        # Cached, so that displaying it right after does not download it
        assert (attachment.cache_dir / VALUE).read_bytes() == Path(path).read_bytes()

    def test_non_image_is_rejected_before_any_request(self, attachment, tmp_path):
        path = tmp_path / "notes.png"
        path.write_text("not an image")

        with pytest.raises(ValueError):
            attachment.module.upload(str(path), "vec-1", "photo")

        assert attachment.calls == []

    def test_unsupported_format_is_rejected(self, attachment, tmp_path):
        path = _save_image(tmp_path / "photo.bmp", 40, 30, "BMP")

        with pytest.raises(ValueError):
            attachment.module.upload(path, "vec-1", "photo")

        assert attachment.calls == []

    def test_too_large_file_is_rejected(self, attachment, tmp_path, monkeypatch):
        from plugin_dir.kumoy import constants

        path = _save_image(tmp_path / "photo.png", 40, 30)
        monkeypatch.setattr(
            constants, "MAX_ATTACHMENT_BYTES", os.path.getsize(path) - 1
        )

        with pytest.raises(ValueError):
            attachment.module.upload(path, "vec-1", "photo")

        assert attachment.calls == []


class TestFetch:
    def test_downloads_once_then_uses_cache(self, attachment):
        path = attachment.module.fetch(VALUE)
        assert Path(path).read_bytes() == b"downloaded"

        assert attachment.module.fetch(VALUE) == path
        assert attachment.calls == [("get", VALUE.split(".")[0])]

    @pytest.mark.parametrize(
        "value",
        ["../../etc/passwd", "/etc/passwd", "photo.png", f"{VALUE}/../x", ""],
    )
    def test_arbitrary_text_never_becomes_a_path(self, attachment, value):
        # A text column converted to attachment, or a hand-edited value
        with pytest.raises(ValueError):
            attachment.module.fetch(value)

        assert attachment.calls == []
        assert list(attachment.cache_dir.iterdir()) == []


class TestAttachmentWidget:
    def _layer(self, column: str) -> QgsVectorLayer:
        from plugin_dir.ui.layers.attachment_widget import attachment_widget_setup

        layer = QgsVectorLayer(
            f"Point?crs=EPSG:4326&field={column}:string(255)", "l", "memory"
        )
        layer.setEditorWidgetSetup(0, attachment_widget_setup("vec-1", column))
        layer.startEditing()
        return layer

    def _resource_widget(self, layer, parent, value):
        wrapper = QgsGui.editorWidgetRegistry().create(layer, 0, None, parent)
        widget = wrapper.widget()
        resource = (
            widget
            if isinstance(widget, QgsExternalResourceWidget)
            else widget.findChild(QgsExternalResourceWidget)
        )
        feature = QgsFeature(layer.fields())
        feature.setAttribute(0, value)
        wrapper.setFeature(feature)
        wrapper.setEnabled(True)
        return wrapper, resource

    def test_picking_a_file_uploads_it(
        self, qgis_app, attachment, registered_storage, tmp_path
    ):
        photo = _save_image(tmp_path / "photo.png", 40, 30)
        layer = self._layer("photo")
        parent = QWidget()
        wrapper, resource = self._resource_widget(layer, parent, None)
        parent.show()
        _pump(qgis_app)

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(photo)])
        resource.fileWidget().dropEvent(
            QDropEvent(
                QPointF(5, 5),
                Qt.DropAction.CopyAction,
                mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        _pump(qgis_app)

        assert wrapper.value() == VALUE
        # The vector and column reach the storage through the widget config
        assert attachment.calls[0][:4] == ("create", "vec-1", "photo", "png")
        # The preview of what was just uploaded comes from the cache
        assert not [c for c in attachment.calls if c[0] == "get"]

    def test_showing_a_value_downloads_it(
        self, qgis_app, attachment, registered_storage
    ):
        layer = self._layer("photo")
        parent = QWidget()
        self._resource_widget(layer, parent, VALUE)
        parent.show()
        _pump(qgis_app)

        assert ("get", VALUE.split(".")[0]) in attachment.calls
        assert (attachment.cache_dir / VALUE).exists()

    def test_column_name_with_special_characters(
        self, qgis_app, attachment, registered_storage, tmp_path
    ):
        # The target travels as a QGIS expression literal and as "vector/column"
        photo = _save_image(tmp_path / "photo.png", 40, 30)
        column = "it's a/photo"
        from plugin_dir.ui.layers.attachment_widget import attachment_widget_setup

        layer = QgsVectorLayer("Point?crs=EPSG:4326", "l", "memory")
        layer.dataProvider().addAttributes([QgsField(column, QVariant.String)])
        layer.updateFields()
        layer.setEditorWidgetSetup(0, attachment_widget_setup("vec-1", column))
        layer.startEditing()
        parent = QWidget()
        _, resource = self._resource_widget(layer, parent, None)
        parent.show()
        _pump(qgis_app)

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(photo)])
        resource.fileWidget().dropEvent(
            QDropEvent(
                QPointF(5, 5),
                Qt.DropAction.CopyAction,
                mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        _pump(qgis_app)

        assert attachment.calls[0][:3] == ("create", "vec-1", column)


def test_attachment_columns_get_the_attachment_widget(
    qgis_app, qgis_plugin_path, fake_kumoy_provider
):
    from plugin_dir.kumoy.constants import (
        ATTACHMENT_STORAGE_TYPE,
        ATTACHMENT_TYPE_NAME,
        DATA_PROVIDER_KEY,
    )
    from plugin_dir.ui.layers.attachment_widget import (
        register_attachment_widget_autoconf,
    )

    fake_kumoy_provider.extra_fields = [
        QgsField("photo", QVariant.String, ATTACHMENT_TYPE_NAME, 255),
        QgsField("memo", QVariant.String, "VARCHAR", 255),
    ]
    layer = QgsVectorLayer("project_id=p;vector_id=v", "l", DATA_PROVIDER_KEY)
    assert layer.isValid()
    registry = QgsGui.editorWidgetRegistry()
    registry.initEditors()

    autoconf = register_attachment_widget_autoconf()
    gc.collect()
    photo = registry.findBest(layer, "photo")
    assert photo.type() == "ExternalResource"
    assert photo.config()["StorageType"] == ATTACHMENT_STORAGE_TYPE
    assert registry.findBest(layer, "memo").type() != "ExternalResource"

    # Plugin unload: QGIS cannot unregister it, so it must go inert, not crash
    del autoconf
    gc.collect()
    assert registry.findBest(layer, "photo").type() != "ExternalResource"


def test_split_and_duplicated_features_do_not_inherit_attachments(
    qgis_app, qgis_plugin_path, fake_kumoy_provider
):
    from plugin_dir.kumoy.constants import ATTACHMENT_TYPE_NAME, DATA_PROVIDER_KEY
    from plugin_dir.ui.layers.attachment_widget import set_up_attachment_layers

    def policies(layer, name):
        field = layer.fields().field(name)
        return field.splitPolicy(), field.duplicatePolicy()

    unset = (
        Qgis.FieldDomainSplitPolicy.UnsetField,
        Qgis.FieldDuplicatePolicy.UnsetField,
    )
    photo = QgsField("photo", QVariant.String, ATTACHMENT_TYPE_NAME, 255)
    memo = QgsField("memo", QVariant.String, "VARCHAR", 255)
    fake_kumoy_provider.extra_fields = [photo, memo]
    layer = QgsVectorLayer("project_id=p;vector_id=v", "l", DATA_PROVIDER_KEY)

    set_up_attachment_layers([layer])
    assert policies(layer, "photo") == unset
    assert policies(layer, "memo") == (
        Qgis.FieldDomainSplitPolicy.Duplicate,
        Qgis.FieldDuplicatePolicy.Duplicate,
    )

    # A column added after the layer was opened
    added = QgsField("photo2", QVariant.String, ATTACHMENT_TYPE_NAME, 255)
    fake_kumoy_provider.extra_fields = [photo, memo, added]
    layer.updateFields()
    gc.collect()
    assert policies(layer, "photo2") == unset


def test_unset_attribute_is_sent_as_null(qgis_plugin_path, monkeypatch):
    from plugin_dir.kumoy.api import qgis_vector

    sent = []
    monkeypatch.setattr(
        qgis_vector.ApiClient, "post", lambda endpoint, data: sent.append(data)
    )
    fields = QgsFields()
    fields.append(QgsField("photo", QVariant.String))
    feature = QgsFeature(fields)
    feature.setGeometry(QgsGeometry.fromWkt("Point(0 0)"))
    feature.setAttributes([QgsUnsetAttributeValue()])

    qgis_vector.add_features("vec-1", [feature])

    assert sent[0]["features"][0]["properties"] == {"photo": None}
