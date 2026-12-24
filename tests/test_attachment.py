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
    NULL,
    Qgis,
    QgsApplication,
    QgsEditorWidgetSetup,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsUnsetAttributeValue,
    QgsVectorLayer,
    QgsWkbTypes,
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

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    monkeypatch.setattr(cache, "_get_cache_dir", lambda: str(cache_dir))

    calls: List[tuple] = []

    issued = api.attachment.AttachmentUpload(
        value=VALUE,
        upload_url="https://s3.test/original",
        content_type="image/png",
        thumbnail_upload_url="https://s3.test/thumbnail",
        thumbnail_content_type="image/jpeg",
    )

    def create_attachment(vector_id, ext, size, thumbnail_size):
        calls.append(("create", vector_id, ext, size, thumbnail_size))
        return issued

    def get_attachment(attachment_id):
        calls.append(("get", attachment_id))
        return b"downloaded"

    monkeypatch.setattr(api.attachment, "create_attachment", create_attachment)
    monkeypatch.setattr(api.attachment, "get_attachment", get_attachment)
    monkeypatch.setattr(
        attachment,
        "_put",
        lambda url, data, content_type: calls.append(
            ("put", url, len(data), content_type)
        ),
    )
    return types.SimpleNamespace(
        module=attachment,
        calls=calls,
        cache_dir=cache_dir,
    )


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


class TestStage:
    """選んだ時点では手元に写すだけで、サーバーには何も送らない。"""

    def test_copies_the_image_with_the_extension_of_its_content(
        self, attachment, tmp_path
    ):
        # PNG bytes under a .jpg name: the server serves by extension
        path = _save_image(tmp_path / "photo.jpg", 40, 30, "PNG")
        content = Path(path).read_bytes()

        staged = attachment.module.stage(path)
        os.remove(path)

        assert attachment.module.is_staged(staged)
        assert staged.endswith(".png")
        assert Path(staged).read_bytes() == content
        assert attachment.module.fetch(staged) == staged
        assert attachment.calls == []

    def test_non_image_is_rejected(self, attachment, tmp_path):
        path = tmp_path / "notes.png"
        path.write_text("not an image")

        with pytest.raises(ValueError):
            attachment.module.stage(str(path))

    def test_unsupported_format_is_rejected(self, attachment, tmp_path):
        path = _save_image(tmp_path / "photo.bmp", 40, 30, "BMP")

        with pytest.raises(ValueError):
            attachment.module.stage(path)

    def test_too_large_file_is_rejected(self, attachment, tmp_path, monkeypatch):
        from plugin_dir.kumoy import constants

        path = _save_image(tmp_path / "photo.png", 40, 30)
        monkeypatch.setattr(
            constants, "MAX_ATTACHMENT_BYTES", os.path.getsize(path) - 1
        )

        with pytest.raises(ValueError):
            attachment.module.stage(path)

    @pytest.mark.parametrize("value", [None, "", VALUE, "/home/me/photo.jpg", 1])
    def test_other_values_are_not_staged(self, attachment, value):
        # Only what the user picked is uploaded, not any path in an attribute
        assert not attachment.module.is_staged(value)


class TestSave:
    """編集の保存（プロバイダ）が、手元の画像をアップロードして値を差し替える。"""

    @pytest.fixture
    def provider(self, attachment, monkeypatch):
        from plugin_dir.kumoy import api
        from plugin_dir.kumoy.provider import dataprovider

        class Provider(dataprovider.KumoyDataProvider):
            def __init__(self):  # Skips loading the vector from the server
                self.kumoy_vector = types.SimpleNamespace(
                    id="vec-1",
                    columns=[
                        {"name": "photo", "type": "attachment"},
                        {"name": "memo", "type": "string"},
                    ],
                )
                self.errors: List[str] = []

            def _reload_vector(self):
                pass

            def wkbType(self):
                return QgsWkbTypes.Point

            def pushError(self, msg):
                self.errors.append(msg)

        def record(name):
            return lambda vector_id, *args, **kwargs: attachment.calls.append(
                (name, *args, *kwargs.values())
            )

        monkeypatch.setattr(
            api.qgis_vector, "change_attribute_values", record("change")
        )
        monkeypatch.setattr(
            api.qgis_vector,
            "add_features",
            lambda vector_id, features: attachment.calls.append(
                ("add", [f.attributes() for f in features])
            ),
        )
        return Provider()

    def test_change_uploads_then_writes_the_issued_value(
        self, attachment, provider, tmp_path
    ):
        path = _save_image(tmp_path / "photo.png", 40, 30)
        staged = attachment.module.stage(path)

        # memo holds a staged path too, but only attachment columns are uploaded
        assert provider.changeAttributeValues({7: {1: staged, 2: staged}})

        assert [c[0] for c in attachment.calls] == ["create", "put", "put", "change"]
        assert attachment.calls[0][:4] == (
            "create",
            "vec-1",
            "png",
            os.path.getsize(path),
        )
        assert attachment.calls[-1][1] == [
            {"kumoy_id": 7, "properties": {"photo": VALUE, "memo": staged}}
        ]
        # Cached, so that displaying it right after does not download it
        assert (attachment.cache_dir / VALUE).read_bytes() == Path(path).read_bytes()

    def test_values_already_on_the_server_are_not_uploaded(self, attachment, provider):
        assert provider.changeAttributeValues({7: {1: VALUE}, 8: {1: NULL}})

        assert [c[0] for c in attachment.calls] == ["change"]

    def test_add_uploads_then_writes_the_issued_value(
        self, attachment, provider, tmp_path
    ):
        staged = attachment.module.stage(_save_image(tmp_path / "photo.png", 40, 30))
        feature = QgsFeature(provider.fields())
        feature.setGeometry(QgsGeometry.fromWkt("Point(0 0)"))
        feature["photo"] = staged

        ok, _ = provider.addFeatures([feature])

        assert ok
        assert [c[0] for c in attachment.calls] == ["create", "put", "put", "add"]
        assert attachment.calls[-1][1][0][1] == VALUE

    def test_failed_upload_fails_the_save_without_writing(
        self, attachment, provider, tmp_path, monkeypatch
    ):
        staged = attachment.module.stage(_save_image(tmp_path / "photo.png", 40, 30))

        def fail(*args):
            raise Exception("offline")

        monkeypatch.setattr(attachment.module, "_put", fail)

        assert provider.changeAttributeValues({7: {1: staged}}) is False

        assert [c[0] for c in attachment.calls] == ["create"]
        assert "offline" in provider.errors[0]
        # The edit stays in QGIS, and saving again uploads from here
        assert os.path.exists(staged)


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
        layer.setEditorWidgetSetup(0, attachment_widget_setup())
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

    def test_picking_a_file_stages_it(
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

        assert attachment.module.is_staged(wrapper.value())
        # Neither picking nor previewing it talks to the server
        assert attachment.calls == []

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


def test_attachment_columns_get_the_attachment_widget(
    qgis_app, qgis_plugin_path, fake_kumoy_provider
):
    from plugin_dir.kumoy.constants import ATTACHMENT_TYPE_NAME, DATA_PROVIDER_KEY
    from plugin_dir.ui.layers.attachment_widget import set_up_attachment_layers

    def widget(name):
        return layer.fields().field(name).editorWidgetSetup()

    photo = QgsField("photo", QVariant.String, ATTACHMENT_TYPE_NAME, 255)
    memo = QgsField("memo", QVariant.String, "VARCHAR", 255)
    fake_kumoy_provider.extra_fields = [photo, memo]
    layer = QgsVectorLayer("project_id=p;vector_id=v", "l", DATA_PROVIDER_KEY)

    set_up_attachment_layers([layer])
    assert widget("photo").type() == "ExternalResource"
    assert widget("memo").isNull()

    # A widget the user picked is kept; a column added later is set up
    layer.setEditorWidgetSetup(1, QgsEditorWidgetSetup("TextEdit", {}))
    added = QgsField("photo2", QVariant.String, ATTACHMENT_TYPE_NAME, 255)
    fake_kumoy_provider.extra_fields = [photo, memo, added]
    layer.updateFields()
    assert widget("photo").type() == "TextEdit"
    assert widget("photo2").type() == "ExternalResource"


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


def test_open_attribute_table_shows_saved_values(
    qgis_app, qgis_plugin_path, fake_kumoy_provider
):
    from plugin_dir.kumoy.constants import ATTACHMENT_TYPE_NAME, DATA_PROVIDER_KEY
    from plugin_dir.ui.layers.attachment_widget import set_up_attachment_layers

    photo = QgsField("photo", QVariant.String, ATTACHMENT_TYPE_NAME, 255)
    fake_kumoy_provider.extra_fields = [photo]
    layer = QgsVectorLayer("project_id=p;vector_id=v", "l", DATA_PROVIDER_KEY)
    set_up_attachment_layers([layer])
    refreshed = []
    layer.dataChanged.connect(lambda: refreshed.append(True))

    layer.afterCommitChanges.emit()

    assert refreshed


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
