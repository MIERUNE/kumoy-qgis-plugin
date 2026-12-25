"""カラム型 → QgsField の対応。

サーバーが後から足す型（例: "attachment"）は text で保存される。未知の型を
Bool に落とすと true/false のカラムとして表示されてしまう。
"""

import types

import pytest


@pytest.mark.usefixtures("qgis_plugin_path")
def test_unknown_column_type_becomes_string(qgis_app):
    from qgis.core import QgsVectorDataProvider
    from qgis.PyQt.QtCore import QVariant

    from plugin_dir.kumoy.provider.dataprovider import KumoyDataProvider

    class _Provider(KumoyDataProvider):
        def __init__(self):
            # KumoyDataProvider.__init__ はAPI通信・キャッシュ同期を伴うので飛ばす
            QgsVectorDataProvider.__init__(self, "")
            self.kumoy_vector = types.SimpleNamespace(
                columns=[
                    {"name": "s", "type": "string"},
                    {"name": "i", "type": "integer"},
                    {"name": "f", "type": "float"},
                    {"name": "b", "type": "boolean"},
                    {"name": "photo", "type": "attachment"},
                ]
            )

    fields = _Provider().fields()
    assert {f.name(): f.type() for f in fields} == {
        "kumoy_id": QVariant.LongLong,
        "s": QVariant.String,
        "i": QVariant.LongLong,
        "f": QVariant.Double,
        "b": QVariant.Bool,
        "photo": QVariant.String,
    }


def _provider_with_columns(columns):
    from qgis.core import QgsVectorDataProvider

    from plugin_dir.kumoy.provider.dataprovider import KumoyDataProvider

    class _Provider(KumoyDataProvider):
        def __init__(self):
            # KumoyDataProvider.__init__ はAPI通信・キャッシュ同期を伴うので飛ばす
            QgsVectorDataProvider.__init__(self, "")
            self.kumoy_vector = types.SimpleNamespace(id="vector-1", columns=columns)

    return _Provider()


@pytest.mark.usefixtures("qgis_plugin_path")
def test_locked_column_is_read_only(qgis_app):
    """ロックされたカラムは属性テーブル・フォームで編集できないようにする"""
    provider = _provider_with_columns(
        [
            {"name": "code", "type": "string", "locked": True},
            {"name": "memo", "type": "string", "locked": False},
            # ロック未対応のサーバーは locked を返さない
            {"name": "old", "type": "string"},
        ]
    )

    fields = provider.fields()
    assert {f.name(): f.isReadOnly() for f in fields} == {
        "kumoy_id": False,
        "code": True,
        "memo": False,
        "old": False,
    }


@pytest.mark.usefixtures("qgis_plugin_path")
def test_api_error_is_pushed_as_provider_error(qgis_app, monkeypatch):
    """コミット失敗時にサーバーの理由（ロックなど）がコミットエラーに出る"""
    from plugin_dir.kumoy import api
    from plugin_dir.kumoy.api.error import UnauthorizedError

    def _reject(**_kwargs):
        raise UnauthorizedError("Unauthorized", "Column is locked: code")

    monkeypatch.setattr(api.qgis_vector, "change_attribute_values", _reject)
    provider = _provider_with_columns([{"name": "code", "type": "string"}])

    assert provider.changeAttributeValues({1: {1: "X"}}) is False
    assert any("Column is locked: code" in e for e in provider.errors())


@pytest.mark.usefixtures("qgis_plugin_path")
def test_feature_locks_drop_capabilities(qgis_app):
    """Creation/deletion locks drop their capability; the geometry lock must not.

    Without ChangeGeometries, QGIS split/merge skips the geometry change but still
    commits the added/deleted features, so the server never gets to reject it.
    """
    from qgis.core import QgsVectorDataProvider

    provider = _provider_with_columns([])
    provider.kumoy_vector.role = "ADMIN"

    def caps(creation: bool, deletion: bool, geometry: bool):
        provider.kumoy_vector.featureCreationLocked = creation
        provider.kumoy_vector.featureDeletionLocked = deletion
        provider.kumoy_vector.geometryEditLocked = geometry
        c = provider.capabilities()
        return (
            bool(c & QgsVectorDataProvider.AddFeatures),
            bool(c & QgsVectorDataProvider.DeleteFeatures),
            bool(c & QgsVectorDataProvider.ChangeGeometries),
            bool(c & QgsVectorDataProvider.ChangeAttributeValues),
        )

    assert caps(False, False, False) == (True, True, True, True)
    assert caps(True, False, False) == (False, True, True, True)
    assert caps(False, True, False) == (True, False, True, True)
    assert caps(False, False, True) == (True, True, True, True)
