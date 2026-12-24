"""カラム型 ⇄ QgsField の対応。

サーバーが後から足す型は text で保存される。未知の型を Bool に落とすと
true/false のカラムとして表示されてしまう。

添付カラムは QGIS 上は文字列で、型名（typeName）だけで見分ける。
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
                    {"name": "future", "type": "some-new-type"},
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
        "future": QVariant.String,
    }
    assert fields.field("photo").typeName() == "ATTACHMENT"
    assert fields.field("s").typeName() != "ATTACHMENT"


@pytest.mark.usefixtures("qgis_plugin_path")
def test_add_attributes_sends_attachment_type(qgis_app, monkeypatch):
    from qgis.core import QgsField, QgsVectorDataProvider
    from qgis.PyQt.QtCore import QVariant

    from plugin_dir.kumoy import api
    from plugin_dir.kumoy.provider.dataprovider import KumoyDataProvider

    sent = []

    class _Provider(KumoyDataProvider):
        def __init__(self):
            QgsVectorDataProvider.__init__(self, "")
            self.kumoy_vector = types.SimpleNamespace(id="vec-1", columns=[])

        def _reload_vector(self):
            pass

    monkeypatch.setattr(
        api.qgis_vector,
        "add_attributes",
        lambda vector_id, attributes: sent.extend(attributes),
    )
    # What QGIS hands over when the user picks each type in "New Field"
    assert _Provider().addAttributes(
        [
            QgsField("photo", QVariant.String, "ATTACHMENT", 255),
            QgsField("memo", QVariant.String, "VARCHAR", 255),
            QgsField("n", QVariant.LongLong, "INTEGER"),
        ]
    )
    assert sent == [
        {"name": "photo", "type": "attachment"},
        {"name": "memo", "type": "string"},
        {"name": "n", "type": "integer"},
    ]
