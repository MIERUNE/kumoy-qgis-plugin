"""ベクター編集ダイアログの「許可する操作」欄（ui/browser/vector.py）"""

import types

import pytest


def _detail(**locks):
    return types.SimpleNamespace(
        featureCreationLocked=locks.get("creation", False),
        featureDeletionLocked=False,
        geometryEditLocked=False,
        columns=[
            {"name": "a", "type": "string", "locked": locks.get("a", False)},
            {"name": "b", "type": "string", "locked": False},
        ],
    )


@pytest.mark.usefixtures("qgis_plugin_path")
def test_hidden_when_plan_cannot_lock_and_nothing_is_locked(qgis_app):
    from plugin_dir.ui.browser.vector import _build_lock_section

    assert _build_lock_section(_detail(), False) is None


@pytest.mark.usefixtures("qgis_plugin_path")
def test_only_changed_locks_are_returned(qgis_app):
    from qgis.PyQt.QtWidgets import QCheckBox

    from plugin_dir.ui.browser.vector import _build_lock_section

    group, changes = _build_lock_section(_detail(creation=True, a=True), True)
    assert changes() == {}

    boxes = {cb.text(): cb for cb in group.findChildren(QCheckBox)}
    boxes["Adding features"].setChecked(True)
    boxes["Deleting features"].setChecked(False)
    assert changes() == {"featureCreationLocked": False, "featureDeletionLocked": True}

    boxes["b"].setChecked(False)
    boxes["a"].setChecked(True)
    assert changes()["lockedColumns"] == ["b"]

    # Unlocking the last column must send an empty list, not omit the field
    boxes["b"].setChecked(True)
    assert changes()["lockedColumns"] == []


@pytest.mark.usefixtures("qgis_plugin_path")
def test_off_plan_only_existing_locks_are_editable(qgis_app):
    from qgis.PyQt.QtWidgets import QCheckBox

    from plugin_dir.ui.browser.vector import _build_lock_section

    group, _ = _build_lock_section(_detail(a=True), False)
    enabled = {cb.text(): cb.isEnabled() for cb in group.findChildren(QCheckBox)}
    assert enabled["a"] is True
    assert enabled["b"] is False
    assert enabled["Adding features"] is False


@pytest.mark.usefixtures("qgis_plugin_path")
def test_saved_locks_reach_loaded_layers(qgis_app, monkeypatch):
    from plugin_dir.kumoy import constants
    from plugin_dir.ui.browser import vector as browser_vector

    applied, emitted = [], []

    def layer(vector_id):
        return types.SimpleNamespace(
            providerType=lambda: constants.DATA_PROVIDER_KEY,
            dataProvider=lambda: types.SimpleNamespace(
                vector_id=vector_id,
                apply_locks=lambda latest: applied.append((vector_id, latest)),
            ),
            readOnlyChanged=types.SimpleNamespace(
                emit=lambda: emitted.append(vector_id)
            ),
        )

    project = types.SimpleNamespace(
        mapLayers=lambda: {"l1": layer("v1"), "l2": layer("v2")}
    )
    monkeypatch.setattr(
        browser_vector, "QgsProject", types.SimpleNamespace(instance=lambda: project)
    )
    monkeypatch.setattr(
        browser_vector.api.vector, "get_vector", lambda vector_id: "latest"
    )

    item = types.SimpleNamespace(vector=types.SimpleNamespace(id="v1"))
    browser_vector.VectorItem._apply_locks_to_loaded_layers(item)

    assert applied == [("v1", "latest")]
    assert emitted == ["v1"]
