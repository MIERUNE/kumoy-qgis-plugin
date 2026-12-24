"""添付カラムのレイヤー側の設定。

フォームには QGIS 標準の Attachment ウィジェットを使い、地物を分割・複製したときは
新しい地物の添付欄を空にする（1つの添付を持てる地物は1つだけで、値を写すとサーバーが
保存を拒否する）。コピー＆ペーストは空にできないので、サーバーのエラーに任せる。

プロバイダが返すフィールドに設定を持たせる方法は使えない: QGIS はカラム追加の
コミット時に、編集バッファのフィールドとプロバイダのフィールドを設定込みで比較し、
食い違うとコミットを失敗させる。
"""

from functools import partial
from typing import Iterable

from qgis.core import (
    Qgis,
    QgsEditorWidgetSetup,
    QgsMapLayer,
    QgsProviderRegistry,
    QgsVectorLayer,
)

from ...kumoy import constants

# QgsExternalResourceWidget.DocumentViewerContent / QgsFileWidget.RelativeStorage
_VIEWER_IMAGE = 1
_STORAGE_ABSOLUTE = 0


def attachment_widget_setup(vector_id: str) -> QgsEditorWidgetSetup:
    return QgsEditorWidgetSetup(
        "ExternalResource",
        {
            "StorageType": constants.ATTACHMENT_STORAGE_TYPE,
            # Handed to the storage, which has no other way to know the vector
            "StorageUrl": vector_id,
            # Absolute: the attribute value reaches the storage untouched
            "RelativeStorage": _STORAGE_ABSOLUTE,
            "DocumentViewer": _VIEWER_IMAGE,
            "FileWidget": True,
            "FileWidgetButton": True,
            "FileWidgetFilter": "Images (*.jpg *.jpeg *.png *.webp)",
        },
    )


def set_up_attachment_layers(layers: Iterable[QgsMapLayer]) -> None:
    for layer in layers:
        if layer.providerType() != constants.DATA_PROVIDER_KEY:
            continue
        _set_up_attachment_fields(layer)
        # Columns added while editing, and styles loaded later
        layer.updatedFields.connect(partial(_set_up_attachment_fields, layer))


def _set_up_attachment_fields(layer: QgsVectorLayer) -> None:
    split = Qgis.FieldDomainSplitPolicy.UnsetField
    duplicate = Qgis.FieldDuplicatePolicy.UnsetField
    for index, field in enumerate(layer.fields()):
        if field.typeName() != constants.ATTACHMENT_TYPE_NAME:
            continue
        # Only what differs: every setter marks the project as modified, and
        # setEditorWidgetSetup emits updatedFields again
        if field.splitPolicy() != split:
            layer.setFieldSplitPolicy(index, split)
        if field.duplicatePolicy() != duplicate:
            layer.setFieldDuplicatePolicy(index, duplicate)
        # Keep a widget the user picked
        if field.editorWidgetSetup().isNull():
            uri = QgsProviderRegistry.instance().decodeUri(
                constants.DATA_PROVIDER_KEY, layer.source()
            )
            layer.setEditorWidgetSetup(
                index, attachment_widget_setup(uri.get("vector_id", ""))
            )
