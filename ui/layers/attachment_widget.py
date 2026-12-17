"""添付カラムに QGIS 標準の Attachment ウィジェットを自動で割り当てる。

レイヤーに設定を書き込むのではなく、QGIS の「ウィジェットの自動設定」に答える形に
する。ブラウザから追加したレイヤーでも、保存済みプロジェクトから開いたレイヤーでも、
編集中に追加したカラムでも同じように効き、ユーザーが手動で選んだウィジェットは
そちらが優先される。

プロバイダが返すフィールドに設定を持たせる方法は使えない: QGIS はカラム追加の
コミット時に、編集バッファのフィールドとプロバイダのフィールドをウィジェット設定
込みで比較し、食い違うとコミットを失敗させる。
"""

from qgis.core import (
    QgsEditorWidgetSetup,
    QgsExpression,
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
