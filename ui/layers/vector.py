"""Kumoy vector layers in the open project: sync with the server.

Syncs run while the UI is locked: a modal progress dialog with one Cancel
button, the vectors in parallel (one QgsTask each). Background syncs raced
the user's edits and left layers empty or stale without telling.

When they run:
- layers added to the project; a project read syncs all its layers at once,
  after the read
- after a commit (changes by others, the cache catches up with new fields)
- Sync Data, and login (layers opened while logged out)

A layer whose first download failed or was canceled stays empty; its
indicator tells why and retries when clicked.
"""

from typing import Callable, Dict, Iterable, List, Optional

from qgis.core import QgsProject, QgsVectorLayer
from qgis.PyQt.QtCore import QEventLoop, QTimer
from qgis.PyQt.QtWidgets import QProgressDialog
from qgis.utils import iface

from ... import i18n
from ...kumoy import constants, session
from ...kumoy.api.error import format_api_error
from ...kumoy.provider.dataprovider import sync_events, sync_now
from ...kumoy.tasks import Canceled, FunctionTask, run_task
from ...pyqt_version import Q_EVENT_LOOP_FLAG, exec_event_loop
from ..error_handler import handle_api_error
from ..utils import reload_layer
from . import download_indicator

# A quick sync (a diff) ends before this without a dialog flashing up; user
# input waits meanwhile
_SHOW_DIALOG_AFTER_MS = 300

# Vector ID -> name, to sync at the next _flush()
_pending: Dict[str, str] = {}
# Vector ID -> why its last sync did not finish. Only shown on layers that
# have no data yet
_errors: Dict[str, str] = {}
# Providers that could not open; reported after the project read
_open_errors: List[Exception] = []
# Layer ID -> its afterCommitChanges slot, to disconnect on unload
_commit_slots: Dict[str, Callable[[], None]] = {}
_reading = False  # a project read is adding its layers
_busy = False  # _flush() is running (its dialog spins an event loop)


def register() -> None:
    sync_events.sync_failed.connect(_on_open_failed)
    session.add_listener(_on_session_changed)
    project = QgsProject.instance()
    project.layersAdded.connect(_on_layers_added)
    project.layerLoaded.connect(_on_layer_loaded)
    # The layers are in the tree only after layersAdded
    project.layerTreeRoot().addedChildren.connect(_on_tree_changed)
    for layer in _kumoy_vector_layers():
        _watch_commits(layer)


def unregister() -> None:
    session.remove_listener(_on_session_changed)
    project = QgsProject.instance()
    for signal, slot in (
        (sync_events.sync_failed, _on_open_failed),
        (project.layersAdded, _on_layers_added),
        (project.layerLoaded, _on_layer_loaded),
        (project.layerTreeRoot().addedChildren, _on_tree_changed),
    ):
        try:
            signal.disconnect(slot)
        except TypeError:
            pass  # register() was not called
    for layer in _kumoy_vector_layers():
        slot = _commit_slots.get(layer.id())
        if slot is not None:
            try:
                layer.afterCommitChanges.disconnect(slot)
            except TypeError:
                pass
    _commit_slots.clear()
    _pending.clear()
    _open_errors.clear()
    errors = list(_errors)
    _errors.clear()
    for vector_id in errors:
        _update_indicators(vector_id)


def sync_layers(layers: Iterable[QgsVectorLayer]) -> None:
    """Sync the layers' vectors now, in parallel, behind a modal dialog.

    Returns once all are done or the user canceled. Main thread only.
    """
    for layer in layers:
        _queue(layer)
    _flush()


def sync_open_layers() -> None:
    """Bring the project's Kumoy vectors up to date after login.

    Layers opened while logged out (e.g. a project opened at QGIS startup,
    before the session is loaded) show their cache, or are invalid when there
    was none: recreate the latter, then sync all.
    """
    for layer in QgsProject.instance().mapLayers().values():
        if layer.providerType() == constants.DATA_PROVIDER_KEY and not layer.isValid():
            reload_layer(layer, constants.DATA_PROVIDER_KEY)
    sync_layers(_kumoy_vector_layers())


def _queue(layer: QgsVectorLayer) -> None:
    _pending[layer.dataProvider().vector_id()] = layer.name()


def _schedule_flush() -> None:
    # Out of the signal handler: a layer is added to the tree after
    # layersAdded, and a commit finishes after afterCommitChanges
    QTimer.singleShot(0, _flush)


def _flush() -> None:
    global _busy
    if _busy or _reading:
        return  # _flush() runs again when they end
    _busy = True
    try:
        if not session.is_logged_in():
            _pending.clear()  # login syncs them (sync_open_layers)
        while _pending:
            batch = dict(_pending)
            _pending.clear()
            _sync(batch)
        if _open_errors:
            # A project read without network fails for every layer: report one
            error = _open_errors[0]
            _open_errors.clear()
            handle_api_error(error, title=i18n.tr("Could not load Kumoy data"))
    finally:
        _busy = False


def _sync(names: Dict[str, str]) -> None:
    """Run sync_now for the vectors in parallel and wait behind a dialog."""
    tasks: Dict[str, FunctionTask] = {
        vector_id: run_task(
            i18n.tr("Syncing vector: {}").format(name),
            lambda t, v=vector_id: sync_now(v, t),
            can_cancel=True,
        )
        for vector_id, name in names.items()
    }
    remaining = set(tasks.values())
    loop = QEventLoop()
    parent = iface.mainWindow() if iface is not None else None
    dialog = QProgressDialog("", i18n.tr("Cancel"), 0, 100, parent)
    dialog.setWindowTitle(constants.PLUGIN_NAME)
    dialog.setModal(True)
    dialog.setAutoClose(False)
    dialog.setAutoReset(False)
    # Shown by the timer below, not by QProgressDialog's own (4 s default)
    dialog.setMinimumDuration(_SHOW_DIALOG_AFTER_MS)

    def update() -> None:
        done = len(tasks) - len(remaining)
        progress = sum(
            100.0 if t not in remaining else t.progress() for t in tasks.values()
        )
        dialog.setValue(int(progress / len(tasks)))
        if not dialog.wasCanceled():
            dialog.setLabelText(
                i18n.tr("Syncing Kumoy data ({} of {} done)").format(done, len(tasks))
            )

    # Vector ID -> None (synced), the exception, or Canceled. Recorded as the
    # tasks end: QgsTaskManager deletes them right after
    outcomes: Dict[str, Optional[Exception]] = {}

    def ended(vector_id: str, task: FunctionTask, ok: bool) -> None:
        if ok:
            outcomes[vector_id] = None
        elif task.isCanceled() or task.exception is None:
            outcomes[vector_id] = Canceled()
        else:
            outcomes[vector_id] = task.exception
        remaining.discard(task)
        update()
        if not remaining:
            loop.quit()

    def cancel() -> None:
        dialog.setLabelText(i18n.tr("Canceling…"))
        for task in remaining:
            task.cancel()

    def show() -> None:
        if remaining:
            dialog.show()
        loop.quit()  # wait again, now taking user input (the Cancel button)

    for vector_id, task in tasks.items():
        task.progressChanged.connect(lambda _p: update())
        # Emitted on this thread after the task ends: cannot be missed
        task.taskCompleted.connect(lambda v=vector_id, t=task: ended(v, t, True))
        task.taskTerminated.connect(lambda v=vector_id, t=task: ended(v, t, False))
    dialog.canceled.connect(cancel)
    update()
    QTimer.singleShot(_SHOW_DIALOG_AFTER_MS, show)
    while remaining:
        flags = (
            Q_EVENT_LOOP_FLAG.AllEvents
            if dialog.isVisible()
            else Q_EVENT_LOOP_FLAG.ExcludeUserInputEvents
        )
        exec_event_loop(loop, flags)
    dialog.close()
    dialog.deleteLater()

    failures = []
    for vector_id, error in outcomes.items():
        if error is None:
            _errors.pop(vector_id, None)
        elif isinstance(error, Canceled):
            _errors[vector_id] = i18n.tr("Canceled")
        else:
            _errors[vector_id] = format_api_error(error)
            failures.append(error)
        _update_indicators(vector_id)
    if failures:
        # Offline, every vector fails the same way: report one
        handle_api_error(failures[0], title=i18n.tr("Could not sync Kumoy data"))


def _on_layers_added(layers) -> None:
    added = [layer for layer in layers if _is_kumoy_vector(layer)]
    for layer in added:
        _watch_commits(layer)
        _queue(layer)
    if added:
        _schedule_flush()


def _on_layer_loaded(index: int, count: int) -> None:
    # Emitted around each layer of a project read: (0, n) ... (n, n)
    global _reading
    _reading = index < count
    if not _reading:
        _schedule_flush()


def _on_tree_changed(*_args) -> None:
    for vector_id in list(_errors):
        _update_indicators(vector_id)


def _on_open_failed(_vector_id: str, _message: str, exception: object) -> None:
    if isinstance(exception, Exception):
        _open_errors.append(exception)
        _schedule_flush()


def _on_session_changed() -> None:
    if session.is_logged_in():
        # Not from within the login flow's callbacks
        QTimer.singleShot(0, sync_open_layers)


def _watch_commits(layer: QgsVectorLayer) -> None:
    if layer.id() in _commit_slots:
        return

    def committed() -> None:
        if _is_kumoy_vector(layer):
            _queue(layer)
            _schedule_flush()

    _commit_slots[layer.id()] = committed
    layer.afterCommitChanges.connect(committed)


def _is_kumoy_vector(layer) -> bool:
    return (
        isinstance(layer, QgsVectorLayer)
        and layer.providerType() == constants.DATA_PROVIDER_KEY
        and layer.isValid()
    )


def _kumoy_vector_layers() -> List[QgsVectorLayer]:
    return [
        layer
        for layer in QgsProject.instance().mapLayers().values()
        if _is_kumoy_vector(layer)
    ]


def tooltip(vector_id: str) -> str:
    return i18n.tr(
        "The download from Kumoy did not finish, so this layer is empty: {}\n"
        "Click this icon or use Sync Data to retry."
    ).format(_errors.get(vector_id, ""))


def _retry(vector_id: str, name: str) -> None:
    _pending[vector_id] = name
    _flush()


def _update_indicators(vector_id: str) -> None:
    """Show or remove the indicator on every layer of the vector."""
    layers = [
        layer
        for layer in _kumoy_vector_layers()
        if layer.dataProvider().vector_id() == vector_id
    ]
    empty = [layer for layer in layers if not layer.dataProvider().has_data()]
    download_indicator.hide([layer for layer in layers if layer not in empty])
    if vector_id in _errors and empty:
        name = empty[0].name()
        download_indicator.show_error(
            empty, tooltip(vector_id), lambda: _retry(vector_id, name)
        )
    else:
        download_indicator.hide(empty)
