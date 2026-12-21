"""ベクター編集ダイアログの「許可する操作」欄（ui/browser/vector.py）"""

import types

import pytest


def _detail(can_lock, **locks):
    return types.SimpleNamespace(
        canLockEdits=can_lock,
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

    assert _build_lock_section(_detail(False)) is None


@pytest.mark.usefixtures("qgis_plugin_path")
def test_checked_means_allowed(qgis_app):
    from qgis.PyQt.QtWidgets import QCheckBox

    from plugin_dir.ui.browser.vector import _build_lock_section

    group, values = _build_lock_section(_detail(True, creation=True, a=True))
    assert values() == {
        "featureCreationLocked": True,
        "featureDeletionLocked": False,
        "geometryEditLocked": False,
        "lockedColumns": ["a"],
    }

    boxes = {cb.text(): cb for cb in group.findChildren(QCheckBox)}
    boxes["b"].setChecked(False)
    boxes["a"].setChecked(True)
    assert values()["lockedColumns"] == ["b"]


@pytest.mark.usefixtures("qgis_plugin_path")
def test_off_plan_only_existing_locks_are_editable(qgis_app):
    from qgis.PyQt.QtWidgets import QCheckBox

    from plugin_dir.ui.browser.vector import _build_lock_section

    group, _ = _build_lock_section(_detail(False, a=True))
    enabled = {cb.text(): cb.isEnabled() for cb in group.findChildren(QCheckBox)}
    assert enabled["a"] is True
    assert enabled["b"] is False
    assert enabled["Adding features"] is False
