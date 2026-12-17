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
