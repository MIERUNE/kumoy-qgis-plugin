"""添付カラムのレイヤー側の設定。ウィジェットの自動割り当てと、分割・複製時の扱い。

ウィジェットは、レイヤーに設定を書き込むのではなく、QGIS の「ウィジェットの自動設定」に
答える形にする。ブラウザから追加したレイヤーでも、保存済みプロジェクトから開いたレイヤーでも、
編集中に追加したカラムでも同じように効き、ユーザーが手動で選んだウィジェットは
そちらが優先される。

プロバイダが返すフィールドに設定を持たせる方法は使えない: QGIS はカラム追加の
コミット時に、編集バッファのフィールドとプロバイダのフィールドをウィジェット設定
込みで比較し、食い違うとコミットを失敗させる。分割・複製時の扱い（ポリシー）も同じ比較に
含まれるため、こちらはレイヤーに設定する。
"""

from functools import partial
from typing import Iterable

from qgis.core import (
    Qgis,
    QgsEditorWidgetSetup,
    QgsExpression,
    QgsMapLayer,
    QgsProperty,
    QgsPropertyCollection,
    QgsProviderRegistry,
    QgsVectorLayer,
)
from qgis.gui import QgsEditorWidgetAutoConfPlugin, QgsEditorWidgetWrapper, QgsGui
from qgis.PyQt import sip

from ...kumoy import constants

# QgsExternalResourceWidget.DocumentViewerContent / QgsFileWidget.RelativeStorage
_VIEWER_IMAGE = 1
_STORAGE_ABSOLUTE = 0


def attachment_widget_setup(vector_id: str, column: str) -> QgsEditorWidgetSetup:
    properties = QgsPropertyCollection()
    # Evaluated on upload and handed to the storage, which has no other way
    # to know which vector and column the file is for
    properties.setProperty(
        QgsEditorWidgetWrapper.Property.StorageUrl,
        QgsProperty.fromExpression(QgsExpression.quotedString(f"{vector_id}/{column}")),
    )
    return QgsEditorWidgetSetup(
        "ExternalResource",
        {
            "StorageType": constants.ATTACHMENT_STORAGE_TYPE,
            # Absolute: the attribute value reaches the storage untouched
            "RelativeStorage": _STORAGE_ABSOLUTE,
            "DocumentViewer": _VIEWER_IMAGE,
            "FileWidget": True,
            "FileWidgetButton": True,
            "FileWidgetFilter": "Images (*.jpg *.jpeg *.png *.webp)",
            "PropertyCollection": properties.toVariant(
                QgsEditorWidgetWrapper.propertyDefinitions()
            ),
        },
    )


class _AttachmentWidgetAutoConf(QgsEditorWidgetAutoConfPlugin):
    def editorWidgetSetup(self, vl: QgsVectorLayer, fieldName: str):
        field_index = vl.fields().indexOf(fieldName)
        if (
            vl.providerType() != constants.DATA_PROVIDER_KEY
            or field_index < 0
            or vl.fields().field(field_index).typeName()
            != constants.ATTACHMENT_TYPE_NAME
        ):
            return QgsEditorWidgetSetup(), 0

        vector_id = (
            QgsProviderRegistry.instance()
            .decodeUri(constants.DATA_PROVIDER_KEY, vl.source())
            .get("vector_id", "")
        )
        # Above the scores of QGIS's own guesses (10: field type, 20: database)
        return attachment_widget_setup(vector_id, fieldName), 100


def register_attachment_widget_autoconf() -> QgsEditorWidgetAutoConfPlugin:
    """自動設定を登録する。戻り値はプラグインがロードされている間、保持すること。

    QGIS に登録解除の手段は無い。所有権を C++ に渡しておくと、Python 側の参照を
    手放した時点（プラグインのアンロード）で何も返さない空の登録になる。所有権を
    渡さずに参照を手放すと、解放済みのオブジェクトが呼ばれてクラッシュする。
    """
    autoconf = _AttachmentWidgetAutoConf()
    sip.transferto(autoconf, None)
    QgsGui.editorWidgetRegistry().registerAutoConfPlugin(autoconf)
    return autoconf


def set_up_attachment_layers(layers: Iterable[QgsMapLayer]) -> None:
    """地物を分割・複製したとき、新しい地物の添付欄を空にする。

    1つの添付を持てる地物は1つだけで、値を写すとサーバーが保存を拒否する。
    コピー＆ペーストにはこの設定が効かないので、サーバーのエラーに任せる。
    """
    for layer in layers:
        if layer.providerType() != constants.DATA_PROVIDER_KEY:
            continue
        _unset_attachments_on_copy(layer)
        # Columns added while editing, and styles loaded later (they reset the
        # duplicate policies)
        layer.updatedFields.connect(partial(_unset_attachments_on_copy, layer))


def _unset_attachments_on_copy(layer: QgsVectorLayer) -> None:
    split = Qgis.FieldDomainSplitPolicy.UnsetField
    duplicate = Qgis.FieldDuplicatePolicy.UnsetField
    for index, field in enumerate(layer.fields()):
        if field.typeName() != constants.ATTACHMENT_TYPE_NAME:
            continue
        # Setting a policy marks the project as modified even if nothing changes
        if field.splitPolicy() != split:
            layer.setFieldSplitPolicy(index, split)
        if field.duplicatePolicy() != duplicate:
            layer.setFieldDuplicatePolicy(index, duplicate)
