from typing import Dict, List, Optional

from qgis.core import (
    NULL,
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsDataProvider,
    QgsFeature,
    QgsFeatureIterator,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsMessageLog,
    QgsProviderRegistry,
    QgsRectangle,
    QgsVectorDataProvider,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import (
    QEventLoop,
    QThread,
    QVariant,
    pyqtSignal,
)
from qgis.PyQt.QtWidgets import QMessageBox, QProgressDialog
from qgis.utils import iface

from ... import i18n
from ...pyqt_version import QT_APPLICATION_MODAL, exec_event_loop
from .. import api, constants, local_cache
from ..api.error import NotFoundError, format_api_error
from .feature_iterator import KumoyFeatureIterator
from .feature_source import KumoyFeatureSource

ADD_MAX_FEATURE_COUNT = 1000
UPDATE_MAX_FEATURE_COUNT = 1000
DELETE_MAX_FEATURE_COUNT = 1000


class SyncWorker(QThread):
    """Worker thread for sync_local_cache operation"""

    # finished は QThread 組み込みシグナルを使用する（run()終了時に自動emit）
    error = pyqtSignal(str)
    progress = pyqtSignal(int)

    def __init__(self, kumoy_vector, fields, wkb_type):
        super().__init__()
        self.vector = kumoy_vector
        self.fields = fields
        self.wkb_type = wkb_type
        self.total_features = max(self.vector.count, 1)

    def run(self):
        try:

            def on_progress_update(processed_count):
                percent = int((processed_count / self.total_features) * 100)
                self.progress.emit(min(percent, 100))

            local_cache.vector.sync_local_cache(
                self.vector.id,
                self.fields,
                self.wkb_type,
                progress_callback=on_progress_update,
            )
        except Exception as e:
            self.error.emit(format_api_error(e))


def parse_uri(
    uri: str,
) -> tuple[str, str, str, str]:
    kumoyProviderMetadata = QgsProviderRegistry.instance().providerMetadata(
        constants.DATA_PROVIDER_KEY
    )
    parsed_uri = kumoyProviderMetadata.decodeUri(uri)

    project_id = parsed_uri.get("project_id", "")
    vector_id = parsed_uri.get("vector_id", "")
    vector_name = parsed_uri.get("vector_name", "")
    subset = parsed_uri.get("subset", "")

    # check parsing results
    if vector_id == "" or project_id == "":
        raise ValueError("Invalid URI. 'project_id' and 'vector_id' are required.")

    return (project_id, vector_id, vector_name, subset)


class KumoyDataProvider(QgsVectorDataProvider):
    def __init__(
        self,
        uri="",
        providerOptions=QgsDataProvider.ProviderOptions(),
        flags=QgsDataProvider.ReadFlags(),
    ):
        super().__init__(uri)
        self._is_valid = False
        self._crs = QgsCoordinateReferenceSystem("EPSG:4326")
        self._subset_string = ""
        self.cached_layer = None

        # store arguments
        self._uri = uri
        self._provider_options = providerOptions
        self._flags = flags

        # Parse the URI
        self.project_id, self.vector_id, self.vector_name, subset = parse_uri(uri)

        # local cache
        self.kumoy_vector: Optional[api.vector.KumoyVectorDetail] = None
        self.cached_layer: Optional[QgsVectorLayer] = None
        self._reload_vector()

        if self.kumoy_vector is None:
            return

        self.cached_layer = local_cache.vector.get_layer(self.kumoy_vector.id)

        # Apply subset string from URI (persisted across project save/reload)
        if subset:
            self.setSubsetString(subset, update_feature_count=False)

        self._is_valid = True

        # Set native types based on PostgreSQL data type constraints
        self.setNativeTypes(
            [
                # INTEGER: 4-byte signed integer (-2147483648 to +2147483647)
                QgsVectorDataProvider.NativeType(
                    type=QVariant.LongLong,
                    typeDesc="Integer",
                    subType=QVariant.LongLong,
                    typeName="INTEGER",
                    minLen=0,  # Not applicable for integers
                    maxLen=0,  # Not applicable for integers
                    minPrec=0,  # Not applicable for integers
                    maxPrec=0,  # Not applicable for integers
                ),
                # DOUBLE PRECISION: 8-byte floating-point number, variable precision
                QgsVectorDataProvider.NativeType(
                    type=QVariant.Double,
                    typeDesc="Double Precision",
                    subType=QVariant.Double,
                    typeName="DOUBLE PRECISION",
                    minLen=0,  # Not applicable for floats
                    maxLen=0,  # Not applicable for floats
                    minPrec=0,  # Variable precision
                    maxPrec=15,  # PostgreSQL double precision has about 15 decimal digits precision
                ),
                # BOOLEAN: true/false
                QgsVectorDataProvider.NativeType(
                    type=QVariant.Bool,
                    typeDesc="Boolean",
                    subType=QVariant.Bool,
                    typeName="BOOLEAN",
                    minLen=0,  # Not applicable for boolean
                    maxLen=0,  # Not applicable for boolean
                    minPrec=0,  # Not applicable for boolean
                    maxPrec=0,  # Not applicable for boolean
                ),
                # VARCHAR: variable length character string with limit
                QgsVectorDataProvider.NativeType(
                    type=QVariant.String,
                    typeDesc="Varchar",
                    subType=QVariant.String,
                    typeName="VARCHAR",
                    minLen=constants.MAX_CHARACTERS_STRING_FIELD,  # Minimum length for our system
                    maxLen=constants.MAX_CHARACTERS_STRING_FIELD,  # Maximum length for our system
                    minPrec=0,  # Not applicable for varchar
                    maxPrec=0,  # Not applicable for varchar
                ),
            ]
        )

    def _reload_vector(self):
        """Refresh local cache"""
        try:
            self.kumoy_vector = api.vector.get_vector(self.vector_id)
        except NotFoundError:
            QMessageBox.information(
                None,
                i18n.tr("Vector not found"),
                i18n.tr("The following vector does not exist: {}").format(
                    self.vector_name
                ),
            )
            return

        # Show loading dialog for sync_local_cache operation
        progress = QProgressDialog(
            i18n.tr("Syncing: {}").format(self.kumoy_vector.name),
            i18n.tr("Cancel"),
            0,
            0,
            iface.mainWindow(),  # Parent to center on QGIS window
        )
        progress.setWindowTitle(i18n.tr("Data Sync"))
        progress.setWindowModality(QT_APPLICATION_MODAL)
        progress.setMinimumDuration(0)  # Show immediately
        progress.setAutoClose(False)  # Don't auto-close
        progress.setAutoReset(False)  # Don't auto-reset
        progress.setRange(0, 100)
        progress.setValue(0)
        progress.show()

        # Create event loop for non-blocking operation
        loop = QEventLoop()
        sync_cancelled = False
        sync_error = None

        # Create and configure worker thread
        sync_worker = SyncWorker(
            self.kumoy_vector,
            self.fields(),
            self.wkbType(),
        )

        def on_sync_finished():
            loop.quit()

        def on_sync_error(error_message):
            nonlocal sync_error
            sync_error = error_message
            loop.quit()

        def on_progress_cancelled():
            nonlocal sync_cancelled
            sync_cancelled = True
            if sync_worker.isRunning():
                sync_worker.terminate()
                sync_worker.wait()
            loop.quit()

        def on_worker_progress(percent):
            progress.setValue(percent)

        # Connect signals
        sync_worker.finished.connect(on_sync_finished)
        sync_worker.error.connect(on_sync_error)
        sync_worker.progress.connect(on_worker_progress)
        progress.canceled.connect(on_progress_cancelled)

        # sync 中に clear/再生成が走っても GPKG ファイルロックが残らないよう、
        # 既存の cached_layer を sync 開始前に解放しておく（特にWindows対策）
        if self.cached_layer is not None:
            del self.cached_layer
            self.cached_layer = None

        # Start sync in background and wait for completion
        sync_worker.start()
        exec_event_loop(loop)  # This keeps UI responsive while waiting

        # Clean up
        progress.accept()
        sync_worker.deleteLater()

        # Handle results
        if sync_cancelled:
            # キャンセル時はレイヤーを追加したくないので例外を投げる
            raise Exception(i18n.tr("Sync cancelled by user"))
        elif sync_error:
            # Log error but continue with existing cached data
            QgsMessageLog.logMessage(
                i18n.tr("Sync error: {}").format(sync_error), "Kumoy", Qgis.Warning
            )
            iface.messageBar().pushMessage(
                i18n.tr("Sync error"),
                i18n.tr("Failed to sync {}: {}").format(
                    self.kumoy_vector.name, sync_error
                ),
                level=Qgis.Warning,
            )

        self.cached_layer = local_cache.vector.get_layer(self.kumoy_vector.id)

        # Restore subset string on the new cached layer
        if self._subset_string and self.cached_layer:
            self.cached_layer.setSubsetString(self._subset_string)

        self.clearMinMaxCache()

    @classmethod
    def providerKey(cls) -> str:
        return constants.DATA_PROVIDER_KEY

    @classmethod
    def description(cls) -> str:
        return constants.DATA_PROVIDER_DESCRIPTION

    @classmethod
    def createProvider(cls, uri, providerOptions, flags=QgsDataProvider.ReadFlags()):
        return KumoyDataProvider(uri, providerOptions, flags)

    def featureSource(self):
        return KumoyFeatureSource(self)

    def wkbType(self) -> QgsWkbTypes:
        if self.kumoy_vector is None:
            return QgsWkbTypes.Unknown
        if self.kumoy_vector.type == "POINT":
            return QgsWkbTypes.Point
        elif self.kumoy_vector.type == "LINESTRING":
            return QgsWkbTypes.LineString
        elif self.kumoy_vector.type == "POLYGON":
            return QgsWkbTypes.Polygon
        else:
            return QgsWkbTypes.Unknown

    def name(self) -> str:
        """Return the name of provider

        :return: Name of provider
        :rtype: str
        """
        return self.providerKey()

    def featureCount(self) -> int:
        """Return the feature count, respecting subset string if set."""
        if not self.cached_layer:
            return 0
        return self.cached_layer.featureCount()

    def fields(self) -> QgsFields:
        fs = QgsFields()
        fs.append(QgsField("kumoy_id", QVariant.LongLong))
        if self.kumoy_vector is None:
            return fs
        for column in self.kumoy_vector.columns:
            k = column["name"]
            v = column["type"]

            len = 0
            if v == "integer":
                data_type = QVariant.LongLong
            elif v == "float":
                data_type = QVariant.Double
            elif v == "boolean":
                data_type = QVariant.Bool
            else:
                # Types added to the server later (e.g. "attachment") are stored
                # as text. Falling back to Bool would show them as true/false.
                data_type = QVariant.String
                len = constants.MAX_CHARACTERS_STRING_FIELD

            f = QgsField(k, data_type)
            if len > 0:
                f.setLength(len)
            # Locked columns are deliberately not marked read-only. QGIS would apply
            # that to new features too, whose values the server accepts, and would
            # abort a commit when the flag changes on reload. The server rejects
            # changes to existing values.
            fs.append(f)

        return fs

    def extent(self) -> QgsRectangle:
        if self._subset_string and self.cached_layer:
            return self.cached_layer.extent()
        if self.kumoy_vector is None:
            return QgsRectangle()
        return QgsRectangle(*self.kumoy_vector.extent)

    def isValid(self) -> bool:
        return self._is_valid

    def geometryType(self) -> QgsWkbTypes:
        if self.kumoy_vector is None:
            return QgsWkbTypes.Unknown
        if self.kumoy_vector.type == "POINT":
            return QgsWkbTypes.Point
        elif self.kumoy_vector.type == "LINESTRING":
            return QgsWkbTypes.LineString
        elif self.kumoy_vector.type == "POLYGON":
            return QgsWkbTypes.Polygon
        else:
            return QgsWkbTypes.Unknown

    def crs(self) -> QgsCoordinateReferenceSystem:
        return self._crs

    def supportsSubsetString(self) -> bool:
        return True

    def subsetStringDialect(self) -> str:
        return "GeoPackage query"

    def subsetStringHelpUrl(self) -> str:
        return "https://gdal.org/drivers/vector/gpkg.html"

    def subsetString(self) -> str:
        return self._subset_string

    def setSubsetString(
        self, subset_string: str, update_feature_count: bool = True
    ) -> bool:
        if self.cached_layer:
            if not self.cached_layer.setSubsetString(subset_string):
                return False

        self._subset_string = subset_string

        # Persist subset in the URI so it survives project save/reload
        self._update_uri_subset(subset_string)

        if update_feature_count:
            self.clearMinMaxCache()
            self.updateExtents()
            self.dataChanged.emit()

        return True

    def _update_uri_subset(self, subset_string: str) -> None:
        """Update the data source URI to include/exclude the subset string."""
        metadata = QgsProviderRegistry.instance().providerMetadata(
            constants.DATA_PROVIDER_KEY
        )
        parts = metadata.decodeUri(self._uri)
        if subset_string:
            parts["subset"] = subset_string
        else:
            parts.pop("subset", None)
        new_uri = metadata.encodeUri(parts)
        self._uri = new_uri
        self.setDataSourceUri(new_uri)

    def capabilities(self) -> QgsVectorDataProvider.Capabilities:
        if self.kumoy_vector is None:
            return QgsVectorDataProvider.NoCapabilities
        role = self.kumoy_vector.role

        if role == "OWNER" or role == "ADMIN":
            capabilities = (
                QgsVectorDataProvider.SelectAtId
                | QgsVectorDataProvider.ChangeFeatures
                | QgsVectorDataProvider.ChangeAttributeValues
                # Kept even when geometryEditLocked: without it QGIS silently skips
                # the geometry change in split/merge but still commits the added or
                # deleted features, corrupting data. The server rejects the change.
                | QgsVectorDataProvider.ChangeGeometries
                | QgsVectorDataProvider.AddAttributes
                | QgsVectorDataProvider.DeleteAttributes
            )
            # Server rejects these when locked; hide the tools instead of failing on commit
            if not self.kumoy_vector.featureCreationLocked:
                capabilities |= QgsVectorDataProvider.AddFeatures
            if not self.kumoy_vector.featureDeletionLocked:
                capabilities |= QgsVectorDataProvider.DeleteFeatures
            return capabilities
        elif role == "MEMBER":
            return (
                QgsVectorDataProvider.SelectAtId
                | QgsVectorDataProvider.ReadLayerMetadata
            )

        return QgsVectorDataProvider.NoCapabilities

    def getFeatures(self, request=QgsFeatureRequest()) -> QgsFeature:
        return QgsFeatureIterator(
            KumoyFeatureIterator(KumoyFeatureSource(self), request)
        )

    def deleteFeatures(self, kumoy_ids: list[int]) -> bool:
        # Process in chunks of 1000 to avoid server limits
        for i in range(0, len(kumoy_ids), DELETE_MAX_FEATURE_COUNT):
            chunk = kumoy_ids[i : i + DELETE_MAX_FEATURE_COUNT]
            try:
                api.qgis_vector.delete_features(self.kumoy_vector.id, chunk)
            except Exception as e:
                self._push_api_error(e)
                return False
        self._reload_vector()
        return True

    def addFeatures(self, features: List[QgsFeature], flags=None):
        candidates: list[QgsFeature] = list(
            filter(
                lambda f: (
                    f.hasGeometry() and (f.geometry().wkbType() == self.wkbType())
                ),
                features,
            )
        )

        if len(candidates) == 0:
            # 何もせず終了
            return True, []

        # 地物追加APIには地物数制限があるので、それを上回らないよう分割リクエストする
        for i in range(0, len(features), ADD_MAX_FEATURE_COUNT):
            sliced = candidates[i : i + ADD_MAX_FEATURE_COUNT]
            try:
                api.qgis_vector.add_features(self.kumoy_vector.id, sliced)
            except Exception as e:
                self._push_api_error(e)
                return False, candidates[0:i]

        # reload
        self._reload_vector()
        return True, candidates

    def apply_locks(self, latest: api.vector.KumoyVectorDetail) -> None:
        """Adopt the locks of `latest` without syncing features or columns."""
        if self.kumoy_vector is None:
            return
        self.kumoy_vector.featureCreationLocked = latest.featureCreationLocked
        self.kumoy_vector.featureDeletionLocked = latest.featureDeletionLocked
        self.kumoy_vector.geometryEditLocked = latest.geometryEditLocked
        locked = {c["name"] for c in latest.columns if c.get("locked")}
        for column in self.kumoy_vector.columns:
            column["locked"] = column["name"] in locked

    def _current_locked_values(self, feature_ids: List[int]) -> Dict[int, dict]:
        """Cached values of the locked columns, as {feature_id: {name: value}}."""
        locked = [c["name"] for c in self.kumoy_vector.columns if c.get("locked")]
        if not locked or self.cached_layer is None:
            return {}
        request = QgsFeatureRequest().setFilterFids(feature_ids)
        request.setFlags(QgsFeatureRequest.NoGeometry)
        return {
            f.id(): {
                name: None if f[name] == NULL else f[name]
                for name in locked
                if f.fieldNameIndex(name) >= 0
            }
            for f in self.cached_layer.getFeatures(request)
        }

    def changeAttributeValues(self, attr_map: Dict[str, dict]) -> bool:
        attribute_items = []
        locked_values = self._current_locked_values([int(fid) for fid in attr_map])

        for feature_id, raw_attr in attr_map.items():
            # raw_attr = {0: value, 1: value, ...}
            # preprocess as { field_name: value, ... }
            properties = {}
            for idx, value in raw_attr.items():
                field_name = self.fields().field(idx).name()
                if field_name == "kumoy_id":
                    # Skip kumoy_id as it is not a valid field for update
                    continue

                # Handle QGIS NULL values
                if value == NULL:
                    value = None

                # QGIS merge tools write every column, but the server rejects any
                # request naming a locked one, even if its value is unchanged
                current = locked_values.get(int(feature_id), {})
                if field_name in current and current[field_name] == value:
                    continue

                properties[field_name] = value

            if properties:
                attribute_items.append(
                    {"kumoy_id": int(feature_id), "properties": properties}
                )

        if not attribute_items:
            return True

        # Process in chunks of 1000 to avoid server limits
        total_items = len(attribute_items)
        for i in range(0, total_items, UPDATE_MAX_FEATURE_COUNT):
            chunk = attribute_items[i : i + UPDATE_MAX_FEATURE_COUNT]
            try:
                api.qgis_vector.change_attribute_values(
                    vector_id=self.kumoy_vector.id, attribute_items=chunk
                )
            except Exception as e:
                self._push_api_error(e)
                return False

        self._reload_vector()
        return True

    def changeGeometryValues(self, geometry_map: Dict[str, QgsGeometry]) -> bool:
        geometry_items = [
            {"kumoy_id": int(feature_id), "geom": geometry.asWkb()}
            for feature_id, geometry in geometry_map.items()
        ]

        # Process in chunks of 1000 to avoid server limits
        for i in range(0, len(geometry_items), UPDATE_MAX_FEATURE_COUNT):
            chunk = geometry_items[i : i + UPDATE_MAX_FEATURE_COUNT]
            try:
                api.qgis_vector.change_geometry_values(
                    vector_id=self.kumoy_vector.id, geometry_items=chunk
                )
            except Exception as e:
                self._push_api_error(e)
                return False

        self._reload_vector()
        return True

    def addAttributes(self, attributes: List[QgsField]) -> bool:
        # Convert QgsField list to list of {name, type}
        attr_list = []
        for field in attributes:
            # Map QGIS field types to our supported types
            field_type = "string"  # Default to string
            if field.type() == QVariant.LongLong:
                field_type = "integer"
            elif field.type() == QVariant.Double:
                field_type = "float"
            elif field.type() == QVariant.Bool:
                field_type = "boolean"

            attr_list.append({"name": field.name(), "type": field_type})

        # Call the API to add attributes
        try:
            api.qgis_vector.add_attributes(
                vector_id=self.kumoy_vector.id, attributes=attr_list
            )
        except Exception as e:
            self._push_api_error(e)
            return False

        self._reload_vector()
        return True

    def deleteAttributes(self, attribute_ids: List[int]) -> bool:
        # Convert field indices to field names
        attribute_names = [self.fields().field(idx).name() for idx in attribute_ids]

        # Call the API to delete attributes
        try:
            api.qgis_vector.delete_attributes(
                vector_id=self.kumoy_vector.id, attribute_names=attribute_names
            )
        except Exception as e:
            self._push_api_error(e)
            return False

        self._reload_vector()
        return True

    def _push_api_error(self, e: Exception) -> None:
        # Without this QGIS only reports a generic commit failure, and the server's
        # reason (e.g. a locked column or exceeded quota) never reaches the user.
        self.pushError(format_api_error(e))
