"""Kumoy layers in the open project: download and sync their data.

Runs while the UI is locked: a modal progress dialog with one Cancel button,
the data in parallel (one QgsTask each). Background syncs raced the user's
edits and left layers empty or stale without telling.

What runs:
- vectors sync with the server (a diff once cached)
- rasters whose COG is not cached download it; until then the layer is an
  empty placeholder (kumoy/provider/raster_dataprovider.py)

When:
- layers added to the project; a project read does all its layers at once,
  after the read
- after a vector commit (changes by others, the cache catches up with new
  fields)
- Sync Data, and login (layers opened while logged out)

A layer the user just added that ends up without data (canceled, failed) is
removed again. Layers of a project read stay empty; Sync Data retries them.
"""

from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from qgis.core import QgsMapLayer, QgsProject, QgsRasterLayer, QgsVectorLayer
from qgis.PyQt.QtCore import QEventLoop, QTimer
from qgis.PyQt.QtWidgets import QProgressDialog
from qgis.utils import iface

from ... import i18n
from ...kumoy import constants, download, session
from ...kumoy.provider.dataprovider import sync_events, sync_now
from ...kumoy.provider.raster_dataprovider import parse_uri
from ...kumoy.tasks import Canceled, FunctionTask, run_task
from ...pyqt_version import Q_EVENT_LOOP_FLAG, exec_event_loop
from ..error_handler import handle_api_error
from ..utils import reload_layer

# A quick sync (a diff) ends before this without a dialog flashing up; user
# input waits meanwhile
_SHOW_DIALOG_AFTER_MS = 300


@dataclass
class _Job:
    description: str  # of its task
    run: Callable[[FunctionTask], object]  # worker thread
    done: Callable[[], None]  # main thread, after run succeeded


# ("vector" | "raster", ID) -> job to run at the next _flush()
_pending: Dict[Tuple[str, str], _Job] = {}
# Layer ID -> its job's key, of layers the user (not a project read) added
# since the last _flush()
_added: Dict[str, Tuple[str, str]] = {}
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
    for layer in _kumoy_layers():
        _watch_commits(layer)


def unregister() -> None:
    session.remove_listener(_on_session_changed)
    project = QgsProject.instance()
    for signal, slot in (
        (sync_events.sync_failed, _on_open_failed),
        (project.layersAdded, _on_layers_added),
        (project.layerLoaded, _on_layer_loaded),
    ):
        try:
            signal.disconnect(slot)
        except TypeError:
            pass  # register() was not called
    for layer in project.mapLayers().values():
        slot = _commit_slots.get(layer.id())
        if slot is not None:
            try:
                layer.afterCommitChanges.disconnect(slot)
            except TypeError:
                pass
    _commit_slots.clear()
    _pending.clear()
    _added.clear()
    _open_errors.clear()


def needs_sync(layer: QgsMapLayer) -> bool:
    """A Kumoy vector that can sync now, or a raster still without its COG."""
    if _is_kumoy_vector(layer):
        return not layer.isEditable()
    return _is_raster_placeholder(layer)


def sync_layers(layers: Iterable[QgsMapLayer]) -> None:
    """Sync the layers' data now, in parallel, behind a modal dialog.

    Returns once all are done or the user canceled. Main thread only.
    """
    for layer in layers:
        _queue(layer)
    _flush()


def sync_open_layers() -> None:
    """Bring the project's Kumoy layers up to date after login.

    Layers opened while logged out (e.g. a project opened at QGIS startup,
    before the session is loaded) show their cache, are empty placeholders
    (rasters) or are invalid (vectors without a cache): recreate the latter,
    then sync all.
    """
    for layer in QgsProject.instance().mapLayers().values():
        if layer.providerType() == constants.DATA_PROVIDER_KEY and not layer.isValid():
            reload_layer(layer, constants.DATA_PROVIDER_KEY)
    sync_layers(_kumoy_layers())


def _queue(layer: QgsMapLayer) -> Optional[Tuple[str, str]]:
    """Queue the layer's job; return its key (None: nothing to do)."""
    if _is_kumoy_vector(layer):
        vector_id = layer.dataProvider().vector_id()
        _pending[("vector", vector_id)] = _Job(
            i18n.tr("Syncing vector: {}").format(layer.name()),
            lambda t: sync_now(vector_id, t),
            lambda: None,  # its providers reload themselves (sync_events)
        )
        return ("vector", vector_id)
    elif _is_raster_placeholder(layer):
        raster_id = parse_uri(layer.source())[1]
        _pending[("raster", raster_id)] = _Job(
            i18n.tr("Downloading raster '{}'").format(layer.name()),
            lambda t: download.download_raster(raster_id, t.setProgress, t.isCanceled),
            lambda: _reload_rasters(raster_id),
        )
        return ("raster", raster_id)
    return None


def _reload_rasters(raster_id: str) -> None:
    for layer in QgsProject.instance().mapLayers().values():
        if _is_raster_placeholder(layer) and parse_uri(layer.source())[1] == raster_id:
            reload_layer(layer, constants.RASTER_DATA_PROVIDER_KEY)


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
            _added.clear()
        failed: Set[Tuple[str, str]] = set()
        while _pending:
            batch = dict(_pending)
            _pending.clear()
            ok = _sync(batch)
            failed = (failed - ok) | (set(batch) - ok)
        _remove_failed_added(failed)
        if _open_errors:
            # A project read without network fails for every layer: report one
            error = _open_errors[0]
            _open_errors.clear()
            handle_api_error(error, title=i18n.tr("Could not load Kumoy data"))
    finally:
        _busy = False


def _remove_failed_added(failed: Set[Tuple[str, str]]) -> None:
    project = QgsProject.instance()
    empty = [
        layer_id
        for layer_id, key in _added.items()
        if key in failed
        and project.mapLayer(layer_id) is not None
        and _is_empty(project.mapLayer(layer_id))
    ]
    _added.clear()
    if empty:
        # Deferred: this may run in an event loop nested in the code that
        # added the layers and still uses them
        QTimer.singleShot(0, lambda: project.removeMapLayers(empty))


def _sync(jobs: Dict[Tuple[str, str], _Job]) -> Set[Tuple[str, str]]:
    """Run the jobs in parallel and wait behind a dialog; return those done."""
    tasks: Dict[Tuple[str, str], FunctionTask] = {
        key: run_task(job.description, job.run, can_cancel=True)
        for key, job in jobs.items()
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

    # Key -> None (done), the exception, or Canceled. Recorded as the tasks
    # end: QgsTaskManager deletes them right after
    outcomes: Dict[Tuple[str, str], Optional[Exception]] = {}

    def ended(key: Tuple[str, str], task: FunctionTask, ok: bool) -> None:
        if ok:
            outcomes[key] = None
        elif task.isCanceled() or task.exception is None:
            outcomes[key] = Canceled()
        else:
            outcomes[key] = task.exception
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

    for key, task in tasks.items():
        task.progressChanged.connect(lambda _p: update())
        # Emitted on this thread after the task ends: cannot be missed
        task.taskCompleted.connect(lambda k=key, t=task: ended(k, t, True))
        task.taskTerminated.connect(lambda k=key, t=task: ended(k, t, False))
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
    for key, error in outcomes.items():
        if error is None:
            jobs[key].done()
        elif not isinstance(error, Canceled):
            failures.append(error)
    if failures:
        # Offline, every job fails the same way: report one
        handle_api_error(failures[0], title=i18n.tr("Could not sync Kumoy data"))
    return {key for key, error in outcomes.items() if error is None}


def _on_layers_added(layers) -> None:
    added = [layer for layer in layers if _is_kumoy(layer)]
    for layer in added:
        _watch_commits(layer)
        key = _queue(layer)
        if key is not None and not _reading:
            _added[layer.id()] = key
    if added:
        _schedule_flush()


def _on_layer_loaded(index: int, count: int) -> None:
    # Emitted around each layer of a project read: (0, n) ... (n, n)
    global _reading
    _reading = index < count
    if not _reading:
        _schedule_flush()


def _on_open_failed(_vector_id: str, _message: str, exception: object) -> None:
    if isinstance(exception, Exception):
        _open_errors.append(exception)
        _schedule_flush()


def _on_session_changed() -> None:
    if session.is_logged_in():
        # Not from within the login flow's callbacks
        QTimer.singleShot(0, sync_open_layers)


def _watch_commits(layer: QgsMapLayer) -> None:
    if not isinstance(layer, QgsVectorLayer) or layer.id() in _commit_slots:
        return

    def committed() -> None:
        if _is_kumoy_vector(layer):
            _queue(layer)
            _schedule_flush()

    _commit_slots[layer.id()] = committed
    layer.afterCommitChanges.connect(committed)


def _is_kumoy_vector(layer: QgsMapLayer) -> bool:
    return (
        isinstance(layer, QgsVectorLayer)
        and layer.providerType() == constants.DATA_PROVIDER_KEY
        and layer.isValid()
    )


def _is_raster_placeholder(layer: QgsMapLayer) -> bool:
    if (
        not isinstance(layer, QgsRasterLayer)
        or layer.providerType() != constants.RASTER_DATA_PROVIDER_KEY
    ):
        return False
    provider = layer.dataProvider()
    # A layer that already reads the COG must not be reloaded: that would undo
    # edits made since it opened
    return provider is not None and provider.xSize() == 0


def _is_empty(layer: QgsMapLayer) -> bool:
    if _is_kumoy_vector(layer):
        return not layer.dataProvider().has_data()
    return _is_raster_placeholder(layer)


def _is_kumoy(layer: QgsMapLayer) -> bool:
    """A layer with something to sync or download."""
    return _is_kumoy_vector(layer) or _is_raster_placeholder(layer)


def _kumoy_layers() -> List[QgsMapLayer]:
    return [
        layer
        for layer in QgsProject.instance().mapLayers().values()
        if _is_kumoy(layer)
    ]
