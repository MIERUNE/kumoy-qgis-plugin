from typing import Callable, Literal, Optional, Tuple

from qgis import processing
from qgis.core import (
    Qgis,
    QgsDataItem,
    QgsMessageLog,
    QgsMimeDataUtils,
    QgsProject,
)
from qgis.PyQt.QtWidgets import (
    QAction,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from qgis.utils import iface

from ..error_handler import handle_api_error
from ...kumoy import api, constants, local_cache, vector_layer
from ...kumoy.api.error import UnauthorizedError, format_api_error
from ...pyqt_version import (
    Q_MESSAGEBOX_STD_BUTTON,
    QT_DIALOG_BUTTON_CANCEL,
    QT_DIALOG_BUTTON_OK,
    exec_dialog,
)
from ...kumoy.settings_manager import get_settings
from ..icons import (
    BROWSER_FOLDER_ICON,
    BROWSER_GEOMETRY_LINESTRING_ICON,
    BROWSER_GEOMETRY_POINT_ICON,
    BROWSER_GEOMETRY_POLYGON_ICON,
)
from ... import i18n
from .cache_size import cache_size_text, combined_cache_size, make_clear_cache_action
from .utils import ErrorItem


def _build_lock_section(
    vector: api.vector.KumoyVectorDetail, can_lock: bool
) -> Optional[Tuple[QGroupBox, Callable[[], dict]]]:
    """ "Allowed operations" section, the same as the web edit form.

    Returns the widget and a function giving the changed lock fields for
    UpdateVectorOptions, or None when the plan cannot lock and nothing is locked.
    """
    feature_locks = {
        "featureCreationLocked": (
            i18n.tr("Adding features"),
            vector.featureCreationLocked,
        ),
        "featureDeletionLocked": (
            i18n.tr("Deleting features"),
            vector.featureDeletionLocked,
        ),
        "geometryEditLocked": (
            i18n.tr("Editing locations"),
            vector.geometryEditLocked,
        ),
    }
    if not (
        can_lock
        or any(locked for _, locked in feature_locks.values())
        or any(c.get("locked") for c in vector.columns)
    ):
        return None

    def checkbox(label: str, locked: bool) -> QCheckBox:
        # Checked means allowed, i.e. the inverse of the stored lock
        cb = QCheckBox(label)
        cb.setChecked(not locked)
        # Off the plan, existing locks can still be removed (and put back)
        cb.setEnabled(can_lock or locked)
        return cb

    group = QGroupBox(i18n.tr("Allowed operations"))
    group_layout = QVBoxLayout(group)
    description = QLabel(
        i18n.tr("Unchecked operations cannot be performed from the web or QGIS.")
    )
    description.setWordWrap(True)
    group_layout.addWidget(description)
    if not can_lock:
        unavailable = QLabel(
            i18n.tr(
                "Your current plan cannot restrict operations. "
                "You can still remove restrictions."
            )
        )
        unavailable.setWordWrap(True)
        unavailable.setStyleSheet("color: red;")
        group_layout.addWidget(unavailable)

    feature_boxes = {}
    for key, (label, locked) in feature_locks.items():
        feature_boxes[key] = checkbox(label, locked)
        group_layout.addWidget(feature_boxes[key])

    column_boxes = {}
    if vector.columns:
        group_layout.addWidget(QLabel(i18n.tr("Editing attributes")))
        columns_widget = QWidget()
        columns_layout = QVBoxLayout(columns_widget)
        columns_layout.setContentsMargins(0, 0, 0, 0)
        for column in vector.columns:
            name = column["name"]
            column_boxes[name] = checkbox(name, bool(column.get("locked")))
            columns_layout.addWidget(column_boxes[name])
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(columns_widget)
        scroll.setMaximumHeight(200)
        group_layout.addWidget(scroll)

    def changes() -> dict:
        # Only what the user changed: resending the rest would undo locks that
        # someone else changed while the dialog was open
        changed = {
            key: not cb.isChecked()
            for key, cb in feature_boxes.items()
            if cb.isChecked() == feature_locks[key][1]
        }
        locked_columns = [
            name for name, cb in column_boxes.items() if not cb.isChecked()
        ]
        if locked_columns != [c["name"] for c in vector.columns if c.get("locked")]:
            changed["lockedColumns"] = locked_columns
        return changed

    return group, changes


class VectorItem(QgsDataItem):
    """Vector layer item for browser"""

    def __init__(
        self,
        parent,
        path: str,
        vector: api.vector.KumoyVector,
        role: Literal["ADMIN", "OWNER", "MEMBER"],
    ):
        QgsDataItem.__init__(
            self,
            QgsDataItem.Collection,
            parent=parent,
            name=vector.name,
            path=path,
        )

        self.vector = vector
        self.role = role

        # Set icon based on geometry type
        if vector.type == "POINT":
            self.setIcon(BROWSER_GEOMETRY_POINT_ICON)
        elif vector.type == "LINESTRING":
            self.setIcon(BROWSER_GEOMETRY_LINESTRING_ICON)
        elif vector.type == "POLYGON":
            self.setIcon(BROWSER_GEOMETRY_POLYGON_ICON)

        self.populate()

    def hasDragEnabled(self) -> bool:
        return True

    def mimeUris(self) -> list[QgsMimeDataUtils.Uri]:
        # ドラッグドロップされた際にレイヤーを適切に追加するための実装
        u = QgsMimeDataUtils.Uri()
        u.layerType = "vector"
        u.providerKey = constants.DATA_PROVIDER_KEY
        u.name = self.vector.name
        u.uri = vector_layer.vector_uri(self.vector)
        return [u]

    def build_actions(self, parent: QMenu) -> list[QAction]:
        """Build context menu actions for this item (used by KumoyDataItemGuiProvider)."""
        actions = []

        # Add to map action
        add_action = QAction(i18n.tr("Add to Map"), parent)
        add_action.triggered.connect(self.add_to_map)
        actions.append(add_action)

        # Clear cache action
        actions.append(
            make_clear_cache_action(
                parent,
                i18n.tr("Clear Cache Data"),
                self.cache_size,
                self.clear_cache,
            )
        )

        if self.role in ["ADMIN", "OWNER"]:
            # Edit vector action
            edit_action = QAction(i18n.tr("Edit Vector"), parent)
            edit_action.triggered.connect(self.edit_vector)
            actions.append(edit_action)

            # Delete vector action
            delete_action = QAction(i18n.tr("Delete Vector"), parent)
            delete_action.triggered.connect(self.delete_vector)
            actions.append(delete_action)

        return actions

    def import_vector(self) -> None:
        layer = vector_layer.create_vector_layer(api.vector.get_vector(self.vector.id))
        vector_layer.apply_pixel_based_style(layer)
        QgsProject.instance().addMapLayer(layer)

    def add_to_map(self) -> None:
        """Add vector layer to QGIS map"""
        try:
            self.import_vector()
        except Exception as e:
            handle_api_error(
                e,
                parent=None,
                log_prefix=i18n.tr("Error adding vector to map"),
            )

    def handleDoubleClick(self) -> bool:
        """Handle double-click event by adding the vector layer to the map"""
        self.add_to_map()
        return True  # Return True to indicate we've handled the double-click

    def edit_vector(self) -> None:
        """Edit vector details"""
        # The list item lacks locks and columns, so fetch the detail
        try:
            detail = api.vector.get_vector(self.vector.id)
            can_lock = api.organization.get_organization(
                detail.project.team.organizationId
            ).planSettings.canLockVectorEdits
        except Exception as e:
            handle_api_error(
                e,
                parent=None,
                log_prefix=i18n.tr("Error updating vector"),
            )
            return

        # Create dialog
        dialog = QDialog()
        dialog.setWindowTitle(i18n.tr("Edit Vector"))
        dialog.resize(400, 250)

        # Create layout
        layout = QVBoxLayout()
        form_layout = QFormLayout()

        # Create fields
        name_field = QLineEdit(self.vector.name)
        name_field.setMaxLength(constants.MAX_CHARACTERS_VECTOR_NAME)
        attribution_field = QLineEdit(self.vector.attribution)
        attribution_field.setMaxLength(constants.MAX_CHARACTERS_VECTOR_ATTRIBUTION)

        # Add fields to form
        form_layout.addRow(
            i18n.tr("Name:") + ' <span style="color: red;">*</span>', name_field
        )
        form_layout.addRow(i18n.tr("Attribution:"), attribution_field)

        lock_section = _build_lock_section(detail, can_lock)

        # Create buttons
        button_box = QDialogButtonBox(QT_DIALOG_BUTTON_OK | QT_DIALOG_BUTTON_CANCEL)
        button_box.accepted.connect(dialog.accept)
        button_box.rejected.connect(dialog.reject)

        # Disable OK if name is empty
        ok_button = button_box.button(QT_DIALOG_BUTTON_OK)
        ok_button.setEnabled(bool(name_field.text().strip()))
        name_field.textChanged.connect(
            lambda text: ok_button.setEnabled(bool(text.strip()))
        )

        # Add layouts to dialog
        layout.addLayout(form_layout)
        if lock_section is not None:
            layout.addWidget(lock_section[0])
        layout.addWidget(button_box)
        dialog.setLayout(layout)

        # Show dialog
        result = exec_dialog(dialog)
        if not result:
            return

        # Get values
        new_name = name_field.text()
        new_attribution = attribution_field.text()
        lock_changes = lock_section[1]() if lock_section is not None else {}

        # Update vector
        try:
            updated_vector = api.vector.update_vector(
                self.vector.id,
                api.vector.UpdateVectorOptions(
                    name=new_name,
                    attribution=new_attribution,
                    **lock_changes,
                ),
            )
        except Exception as e:
            handle_api_error(
                e,
                parent=None,
                log_prefix=i18n.tr("Error updating vector"),
            )
            return

        self.vector = updated_vector
        self.setName(updated_vector.name)
        self.refresh()
        if lock_changes:
            self._apply_locks_to_loaded_layers()

    def _apply_locks_to_loaded_layers(self) -> None:
        """Make layers already on the map follow the server's current locks"""
        layers = [
            layer
            for layer in QgsProject.instance().mapLayers().values()
            if layer.providerType() == constants.DATA_PROVIDER_KEY
            and layer.dataProvider().vector_id == self.vector.id
        ]
        if not layers:
            return

        try:
            latest = api.vector.get_vector(self.vector.id)
        except Exception as e:
            handle_api_error(e, parent=None, log_prefix=i18n.tr("Sync error"))
            return

        for layer in layers:
            layer.dataProvider().apply_locks(latest)
            # QGIS re-evaluates the editing tools on this signal
            layer.readOnlyChanged.emit()

    def process_delete_vector(self) -> None:
        """Call API to delete the vector, remove from map and clear cache."""
        api.vector.delete_vector(self.vector.id)

        # Remove from QGIS project if loaded
        for layer in list(QgsProject.instance().mapLayers().values()):
            if (
                layer.providerType() == constants.DATA_PROVIDER_KEY
                and layer.dataProvider().vector_id == self.vector.id
            ):
                QgsProject.instance().removeMapLayer(layer.id())

        local_cache.vector.clear(self.vector.id)

    def delete_vector(self) -> None:
        """Delete the vector"""
        confirm = QMessageBox.question(
            None,
            i18n.tr("Delete Vector"),
            i18n.tr("Are you sure you want to delete vector '{}'?").format(
                self.vector.name
            ),
            Q_MESSAGEBOX_STD_BUTTON.Yes | Q_MESSAGEBOX_STD_BUTTON.No,
            Q_MESSAGEBOX_STD_BUTTON.No,
        )

        if confirm == Q_MESSAGEBOX_STD_BUTTON.Yes:
            try:
                self.process_delete_vector()
            except Exception as e:
                handle_api_error(
                    e,
                    parent=None,
                    log_prefix=i18n.tr("Error deleting vector"),
                )
                return

            self.parent().refresh()
            iface.mapCanvas().refresh()
            iface.messageBar().pushSuccess(
                i18n.tr("Success"),
                i18n.tr("Vector '{}' deleted successfully.").format(self.vector.name),
            )

    def is_loaded_on_map(self) -> bool:
        """Return True if this vector is currently loaded on the QGIS map."""
        for layer in QgsProject.instance().mapLayers().values():
            if (
                layer.providerType() == constants.DATA_PROVIDER_KEY
                and layer.dataProvider().vector_id == self.vector.id
            ):
                return True
        return False

    def cache_size(self) -> int:
        return local_cache.vector.get_cache_size(self.vector.id)

    def process_vector_cache_clear(self) -> bool:
        cleared = local_cache.vector.clear(self.vector.id)
        return cleared

    def clear_cache(self) -> None:
        """Clear cache for this specific vector"""
        if self.is_loaded_on_map():
            iface.messageBar().pushMessage(
                i18n.tr("Cannot Clear Cache"),
                i18n.tr(
                    "Cannot clear cache for vector '{}' while it is loaded on the map. "
                    "Please close the map first."
                ).format(self.vector.name),
            )
            return

        confirm = QMessageBox.question(
            None,
            i18n.tr("Clear Cache Data"),
            i18n.tr(
                "This will clear the local cache for vector '{}' ({}).\n"
                "The cached data will be re-downloaded when you access it next time.\n"
                "Do you want to continue?"
            ).format(self.vector.name, cache_size_text(self.cache_size)),
            Q_MESSAGEBOX_STD_BUTTON.Yes | Q_MESSAGEBOX_STD_BUTTON.No,
            Q_MESSAGEBOX_STD_BUTTON.No,
        )

        if confirm == Q_MESSAGEBOX_STD_BUTTON.Yes:
            if self.process_vector_cache_clear():
                iface.messageBar().pushSuccess(
                    i18n.tr("Success"),
                    i18n.tr("Cache cleared successfully for vector '{}'.").format(
                        self.vector.name
                    ),
                )
            else:
                iface.messageBar().pushMessage(
                    i18n.tr("Cache Clear Failed"),
                    i18n.tr(
                        "Cache could not be cleared for vector '{}'. "
                        "Please try again while vector is not open after restarting QGIS"
                    ).format(self.vector.name),
                )


class VectorRoot(QgsDataItem):
    """Root item for vectors in a project"""

    def __init__(
        self,
        parent,
        name: str,
        path: str,
        organization: api.organization.OrganizationDetail,
        project: api.project.ProjectDetail,
    ):
        QgsDataItem.__init__(
            self,
            QgsDataItem.Collection,
            parent=parent,
            name=name,
            path=path,
        )

        self.setIcon(BROWSER_FOLDER_ICON)

        self.organization = organization
        self.project = project

    def actions(self, parent: QMenu) -> list[QAction]:
        actions = []

        if self.project.role in ["ADMIN", "OWNER"]:
            # New vector action
            new_vector_action = QAction(i18n.tr("Create Vector"), parent)
            new_vector_action.triggered.connect(self.new_vector)
            actions.append(new_vector_action)

            # Upload vector action
            upload_vector_action = QAction(i18n.tr("Upload Vector"), parent)
            upload_vector_action.triggered.connect(self.upload_vector)
            actions.append(upload_vector_action)

        # Clear cache action
        actions.append(
            make_clear_cache_action(
                parent,
                i18n.tr("Clear Vector Cache Data"),
                local_cache.vector.get_total_cache_size,
                self.clear_cache,
            )
        )

        return actions

    def new_vector(self) -> None:
        """Create a new vector layer in the project"""
        try:
            # maxVectors is the org-wide cap, so count usage.vectors (total across
            # Check org-wide vector limit.
            # Re-fetch usage to avoid stale cache.
            organization = api.organization.get_organization(self.organization.id)
            if organization.usage.vectors >= organization.planSettings.maxVectors:
                QMessageBox.critical(
                    None,
                    i18n.tr("Error"),
                    i18n.tr(
                        "You have reached your plan's limit of {} vector layers. "
                        "Please delete one or upgrade your plan to continue."
                    ).format(organization.planSettings.maxVectors),
                )
                return

            dialog = QDialog()
            dialog.setWindowTitle(i18n.tr("Create New Vector Layer"))
            dialog.resize(400, 200)

            # Create layout
            layout = QVBoxLayout()
            form_layout = QFormLayout()

            # Name field
            name_field = QLineEdit()
            name_field.setMaxLength(constants.MAX_CHARACTERS_VECTOR_NAME)
            form_layout.addRow(
                i18n.tr("Name:") + ' <span style="color: red;">*</span>', name_field
            )

            # Type field
            type_field = QComboBox()
            type_field.addItems(["POINT", "LINESTRING", "POLYGON"])
            form_layout.addRow(
                i18n.tr("Geometry Type:") + ' <span style="color: red;">*</span>',
                type_field,
            )

            # Attribution field
            attribution_field = QLineEdit()
            attribution_field.setMaxLength(constants.MAX_CHARACTERS_VECTOR_ATTRIBUTION)
            form_layout.addRow(i18n.tr("Attribution:"), attribution_field)

            # Add description
            description = QLabel(
                i18n.tr("This will create an empty vector layer in the project.")
            )
            description.setWordWrap(True)

            # Buttons
            button_box = QDialogButtonBox(QT_DIALOG_BUTTON_OK | QT_DIALOG_BUTTON_CANCEL)
            button_box.accepted.connect(dialog.accept)
            button_box.rejected.connect(dialog.reject)

            # Disable OK if name is empty
            ok_button = button_box.button(QT_DIALOG_BUTTON_OK)
            ok_button.setEnabled(bool(name_field.text().strip()))
            name_field.textChanged.connect(
                lambda text: ok_button.setEnabled(bool(text.strip()))
            )

            # Add to layout
            layout.addLayout(form_layout)
            layout.addWidget(description)
            layout.addWidget(button_box)
            dialog.setLayout(layout)

            # Show dialog
            result = exec_dialog(dialog)

            if not result:
                return  # User canceled

            # Get values
            name = name_field.text()
            vector_type = type_field.currentText()

            if not name:
                QMessageBox.critical(
                    None,
                    i18n.tr("Error"),
                    i18n.tr("Please enter a name for your vector layer."),
                )
                return

            attribution = attribution_field.text()
            options = api.vector.AddVectorOptions(
                name=name, type=vector_type, attribution=attribution
            )
            api.vector.add_vector(self.project.id, options)
            QgsMessageLog.logMessage(
                i18n.tr(
                    "Successfully created vector layer '{}' in project '{}'"
                ).format(name, self.project.id),
                constants.LOG_CATEGORY,
                Qgis.Info,
            )
            # Refresh to show new vector
            self.refresh()
        except Exception as e:
            handle_api_error(
                e,
                parent=None,
                log_prefix=i18n.tr("Error adding vector"),
            )

    def upload_vector(self) -> None:
        """processingを利用してベクターレイヤーをアップロード"""
        # Execute with dialog
        result = processing.execAlgorithmDialog("kumoy:uploadvector")

        # After dialog closes, refresh if needed
        if result:
            self.refresh()

    def createChildren(self) -> list[QgsDataItem]:
        """Create child items for vectors in project"""
        project_id = get_settings().selected_project_id

        if not project_id:
            return [ErrorItem(self, i18n.tr("No project selected"))]

        # Get vectors for this project
        try:
            vectors = api.vector.get_vectors(project_id)
        except UnauthorizedError as e:
            handle_api_error(e, parent=None)
            return [ErrorItem(self, i18n.tr("Session expired - please log in"))]
        except Exception as e:
            QgsMessageLog.logMessage(
                f"Error loading vectors: {format_api_error(e)}",
                constants.LOG_CATEGORY,
                Qgis.Critical,
            )
            return [ErrorItem(self, i18n.tr("Error loading vectors"))]

        if len(vectors) == 0:
            return [ErrorItem(self, i18n.tr("No vector layers found in this project"))]

        children = []

        # Create VectorItem for each vector
        for idx, vector in enumerate(vectors):
            vector_path = f"{self.path()}/vector/{vector.id}"
            vector_item = VectorItem(self, vector_path, vector, self.project.role)
            vector_item.setSortKey(idx)
            children.append(vector_item)

        return children

    def clear_cache(self) -> None:
        """Clear all vector cache data"""
        # Check if any kumoy vector layer is currently loaded on the map
        for layer in QgsProject.instance().mapLayers().values():
            if layer.providerType() == constants.DATA_PROVIDER_KEY:
                iface.messageBar().pushMessage(
                    i18n.tr("Cannot Clear Cache"),
                    i18n.tr(
                        "Cannot clear vector cache while vector layers are loaded on the map. "
                        "Please close your map first."
                    ),
                )
                return

        # Show confirmation dialog
        confirm = QMessageBox.question(
            None,
            i18n.tr("Clear Vector Cache"),
            i18n.tr(
                "This will clear all locally cached vector files ({}). "
                "Data will be re-downloaded next time you access vectors.\n\n"
                "Continue?"
            ).format(cache_size_text(local_cache.vector.get_total_cache_size)),
            Q_MESSAGEBOX_STD_BUTTON.Yes | Q_MESSAGEBOX_STD_BUTTON.No,
            Q_MESSAGEBOX_STD_BUTTON.No,
        )

        if confirm == Q_MESSAGEBOX_STD_BUTTON.Yes:
            cache_cleared = local_cache.vector.clear_all()

            if cache_cleared:
                QgsMessageLog.logMessage(
                    i18n.tr("All vector cache files cleared successfully."),
                    constants.LOG_CATEGORY,
                    Qgis.Info,
                )
                iface.messageBar().pushSuccess(
                    i18n.tr("Success"),
                    i18n.tr("All vector cache files have been cleared successfully."),
                )
            else:
                iface.messageBar().pushMessage(
                    i18n.tr("Vector Cache Clear Failed"),
                    i18n.tr(
                        "Some vector cache files could not be cleared. "
                        "Please try again after closing QGIS or ensure no files are locked."
                    ),
                )


def add_multiple_vectors(items: list[VectorItem]) -> None:
    errors = []
    for item in items:
        try:
            item.import_vector()
        except UnauthorizedError as e:
            handle_api_error(e, parent=None)
            return
        except Exception as e:
            error_text = format_api_error(e)
            QgsMessageLog.logMessage(
                f"Error adding vector '{item.vector.name}': {error_text}",
                constants.LOG_CATEGORY,
                Qgis.Critical,
            )
            errors.append(f"{item.vector.name}: {error_text}")

    if errors:
        QMessageBox.critical(
            None,
            i18n.tr("Error"),
            i18n.tr("Some vectors could not be added:\n{}").format("\n".join(errors)),
        )


def clear_cache_multiple_vectors(items: list[VectorItem]) -> None:
    loaded_names = [i.vector.name for i in items if i.is_loaded_on_map()]

    if loaded_names:
        iface.messageBar().pushMessage(
            i18n.tr("Cannot Clear Cache"),
            i18n.tr("Cannot clear cache for vectors loaded on the map: {}").format(
                ", ".join(loaded_names)
            ),
        )
        return

    confirm = QMessageBox.question(
        None,
        i18n.tr("Clear Cache Data"),
        i18n.tr(
            "This will clear the local cache for {} vectors ({}).\n"
            "The cached data will be re-downloaded when you access it next time.\n"
            "Do you want to continue?"
        ).format(len(items), cache_size_text(lambda: combined_cache_size(items))),
        Q_MESSAGEBOX_STD_BUTTON.Yes | Q_MESSAGEBOX_STD_BUTTON.No,
        Q_MESSAGEBOX_STD_BUTTON.No,
    )
    if confirm != Q_MESSAGEBOX_STD_BUTTON.Yes:
        return

    failed = [i.vector.name for i in items if not i.process_vector_cache_clear()]

    if failed:
        iface.messageBar().pushMessage(
            i18n.tr("Cache Clear Failed"),
            i18n.tr("Could not clear cache for: {}").format(", ".join(failed)),
        )
    else:
        iface.messageBar().pushSuccess(
            i18n.tr("Success"),
            i18n.tr("Cache cleared successfully for {} vectors.").format(len(items)),
        )


def delete_multiple_vectors(items: list[VectorItem]) -> None:
    names = "\n".join(f"  - {i.vector.name}" for i in items)
    confirm = QMessageBox.question(
        None,
        i18n.tr("Delete Vectors"),
        i18n.tr("Are you sure you want to delete {} vectors?\n{}").format(
            len(items), names
        ),
        Q_MESSAGEBOX_STD_BUTTON.Yes | Q_MESSAGEBOX_STD_BUTTON.No,
        Q_MESSAGEBOX_STD_BUTTON.No,
    )
    if confirm != Q_MESSAGEBOX_STD_BUTTON.Yes:
        return

    errors = []
    deleted_count = 0
    parent_item = items[0].parent() if items else None

    aborted_unauthorized = False
    for item in items:
        try:
            item.process_delete_vector()
            deleted_count += 1
        except UnauthorizedError as e:
            handle_api_error(e, parent=None)
            aborted_unauthorized = True
            break
        except Exception as e:
            error_text = format_api_error(e)
            QgsMessageLog.logMessage(
                f"Error deleting vector '{item.vector.name}': {error_text}",
                constants.LOG_CATEGORY,
                Qgis.Critical,
            )
            errors.append(f"{item.vector.name}: {error_text}")

    if parent_item:
        parent_item.refresh()

    iface.mapCanvas().refresh()

    if aborted_unauthorized:
        return

    if errors:
        QMessageBox.critical(
            None,
            i18n.tr("Error"),
            i18n.tr("Some vectors could not be deleted:\n{}").format("\n".join(errors)),
        )
    else:
        iface.messageBar().pushSuccess(
            i18n.tr("Success"),
            i18n.tr("{} vectors have been deleted successfully.").format(deleted_count),
        )
