"""Kumoy raster provider, its placeholder and the download by ui/layers/sync.py.

download_raster is replaced by a fake that writes the GeoTIFF into the
(temporary) cache.
"""

import os
import threading

import pytest

URI = "project_id=p-1;raster_id=r-2;raster_name=dem;"


def _make_geotiff(path: str):
    from osgeo import gdal, osr

    ds = gdal.GetDriverByName("GTiff").Create(path, 64, 48, 3, gdal.GDT_Byte)
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    ds.SetProjection(srs.ExportToWkt())
    ds.SetGeoTransform([10.0, 0.1, 0, 50.0, 0, -0.1])
    for b in range(1, 4):
        ds.GetRasterBand(b).Fill(b * 40)
    ds.Close()


def _render(layer):
    from qgis.core import (
        QgsCoordinateReferenceSystem,
        QgsMapRendererSequentialJob,
        QgsMapSettings,
        QgsRectangle,
    )
    from qgis.PyQt.QtCore import QSize

    settings = QgsMapSettings()
    settings.setLayers([layer])
    settings.setExtent(QgsRectangle(10, 45.2, 16.4, 50))  # the test raster's
    settings.setOutputSize(QSize(128, 96))
    settings.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
    job = QgsMapRendererSequentialJob(settings)
    job.start()
    job.waitForFinished()
    px = job.renderedImage().pixel(64, 48)
    return (px >> 16) & 0xFF, (px >> 8) & 0xFF, px & 0xFF


@pytest.fixture(scope="module")
def registered_metadata(qgis_app):
    from qgis.core import QgsProviderRegistry

    from plugin_dir.kumoy.provider.raster_dataprovider_metadata import (
        KumoyRasterProviderMetadata,
    )

    # Registering a key twice just returns False
    QgsProviderRegistry.instance().registerProvider(KumoyRasterProviderMetadata())


@pytest.fixture
def env(registered_metadata, qgis_app, tmp_path, monkeypatch):
    """Temporary cache, fake downloads, the sync UI, a clean project after."""
    from types import SimpleNamespace

    from qgis.core import QgsProject

    from plugin_dir.kumoy import download, session
    from plugin_dir.kumoy.local_cache import raster
    from plugin_dir.kumoy.tasks import Canceled
    from plugin_dir.ui.layers import sync as layer_sync

    cache_dir = tmp_path / "rasters"
    cache_dir.mkdir()
    monkeypatch.setattr(raster, "_get_cache_dir", lambda: str(cache_dir))
    monkeypatch.setattr(session, "is_logged_in", lambda: True)
    env = SimpleNamespace(
        downloads=[],
        error=None,
        gate=None,
        reported=[],
        tif=str(cache_dir / "r-2.tif"),
        project_file=str(tmp_path / "map.qgs"),
    )

    def fake_download(raster_id, progress_callback=None, is_canceled=None):
        env.downloads.append(raster_id)
        if env.gate is not None:
            env.gate.wait(10)
        if is_canceled is not None and is_canceled():
            raise Canceled()
        if env.error is not None:
            raise env.error
        _make_geotiff(env.tif)
        return env.tif

    def wait():
        # The UI downloads from a QTimer 0 and blocks until done
        for _ in range(5):
            qgis_app.processEvents()
        assert not layer_sync._busy and not layer_sync._pending

    monkeypatch.setattr(download, "download_raster", fake_download)
    monkeypatch.setattr(
        layer_sync, "handle_api_error", lambda e, **kw: env.reported.append(e)
    )
    env.wait = wait
    env.ui = layer_sync
    layer_sync.register()
    yield env
    env.gate = None
    wait()
    layer_sync.unregister()
    QgsProject.instance().clear()


def _layer(name="dem"):
    from qgis.core import QgsRasterLayer

    from plugin_dir.kumoy import constants

    return QgsRasterLayer(URI, name, constants.RASTER_DATA_PROVIDER_KEY)


def _layers():
    from qgis.core import QgsProject

    return list(QgsProject.instance().mapLayers().values())


class TestParseUri:
    def test_parses_all_parts(self, registered_metadata):
        from plugin_dir.kumoy.provider.raster_dataprovider import parse_uri

        assert parse_uri(URI) == ("p-1", "r-2", "dem")

    def test_requires_ids(self, registered_metadata):
        from plugin_dir.kumoy.provider.raster_dataprovider import parse_uri

        with pytest.raises(ValueError):
            parse_uri("raster_name=dem;")


class TestCached:
    def test_reads_the_cached_cog_without_network(self, env):
        _make_geotiff(env.tif)
        layer = _layer()

        assert layer.isValid()
        assert layer.crs().authid() == "EPSG:4326"
        assert (layer.bandCount(), layer.width(), layer.height()) == (3, 64, 48)
        block = layer.dataProvider().block(1, layer.extent(), 64, 48)
        assert block.value(0, 0) == 40.0

    def test_renders_through_map_job(self, env):
        """The render pipeline clones the provider; a clone that loses the
        Python overrides renders blank (or crashes on a pure virtual)."""
        _make_geotiff(env.tif)
        assert _render(_layer()) == (40, 80, 120)

    def test_added_layer_is_not_reloaded(self, env):
        from qgis.core import QgsProject

        _make_geotiff(env.tif)
        layer = _layer()
        provider = layer.dataProvider()
        QgsProject.instance().addMapLayer(layer)
        env.wait()

        assert env.downloads == []
        assert layer.dataProvider() is provider


class TestPlaceholder:
    def test_uncached_layer_is_valid_and_empty_without_network(self, env):
        layer = _layer()

        assert layer.isValid()  # an invalid layer triggers QGIS's bad-layer dialog
        assert layer.extent().isNull()
        assert layer.dataProvider().xSize() == 0
        assert env.downloads == []

    def test_renders_nothing_without_crashing(self, env):
        assert _render(_layer()) == (255, 255, 255)
        assert env.downloads == []

    def test_worker_thread_downloads_while_opening(self, env):
        """Processing opens layers in a worker thread and needs the data."""
        widths = []
        thread = threading.Thread(target=lambda: widths.append(_layer().width()))
        thread.start()
        thread.join()

        assert widths == [64]
        assert env.downloads == ["r-2"]


class TestDownload:
    def _save_project_with_styled_layer(self, env):
        from qgis.core import QgsProject, QgsRasterRange

        _make_geotiff(env.tif)
        layer = _layer()
        layer.renderer().setOpacity(0.5)
        layer.dataProvider().setUserNoDataValue(3, [QgsRasterRange(7, 7)])
        QgsProject.instance().addMapLayer(layer)
        assert QgsProject.instance().write(env.project_file)
        QgsProject.instance().clear()
        os.remove(env.tif)  # opened on a machine without cache

    def test_project_layer_comes_alive_with_its_saved_style(self, env):
        from qgis.core import QgsProject

        self._save_project_with_styled_layer(env)
        assert QgsProject.instance().read(env.project_file)
        env.wait()

        [layer] = _layers()
        assert env.downloads == ["r-2"]
        assert layer.width() == 64
        assert layer.renderer().type() == "multibandcolor"
        assert layer.renderer().opacity() == 0.5
        [nodata] = layer.dataProvider().userNoDataValues(3)
        assert (nodata.min(), nodata.max()) == (7, 7)
        assert _render(layer) != (255, 255, 255)

    def test_new_layer_gets_default_style_of_the_real_bands(self, env):
        from qgis.core import QgsProject

        layer = _layer()
        assert layer.renderer().type() == "singlebandgray"  # from the placeholder
        QgsProject.instance().addMapLayer(layer)
        env.wait()

        assert layer.renderer().type() == "multibandcolor"
        assert _render(layer) == (40, 80, 120)

    def test_failed_download_reports_and_removes_the_added_layer(self, env):
        from qgis.core import QgsProject

        from plugin_dir.kumoy.api.error import NetworkError

        env.error = NetworkError("offline")
        QgsProject.instance().addMapLayer(_layer())
        env.wait()

        assert env.reported == [env.error]
        assert _layers() == []

    def test_project_layer_stays_on_failure_and_sync_data_retries(self, env):
        from qgis.core import QgsProject

        from plugin_dir.kumoy.api.error import NetworkError

        self._save_project_with_styled_layer(env)
        env.error = NetworkError("offline")
        assert QgsProject.instance().read(env.project_file)
        env.wait()

        [layer] = _layers()
        assert env.reported == [env.error]
        assert env.ui.needs_sync(layer)

        env.error = None
        env.ui.sync_layers([layer])
        env.wait()
        assert layer.width() == 64
        assert layer.renderer().opacity() == 0.5
        assert not env.ui.needs_sync(layer)

    def test_cancel_removes_the_added_layer_quietly(self, env):
        from qgis.core import QgsProject
        from qgis.PyQt.QtCore import QTimer
        from qgis.PyQt.QtWidgets import QApplication, QProgressDialog, QPushButton

        env.gate = threading.Event()

        def click_cancel():
            (dialog,) = [
                w
                for w in QApplication.topLevelWidgets()
                if isinstance(w, QProgressDialog) and w.isVisible()
            ]
            dialog.findChild(QPushButton).click()
            env.gate.set()

        QTimer.singleShot(1000, click_cancel)  # the dialog shows after 300 ms
        QgsProject.instance().addMapLayer(_layer())
        env.wait()

        assert env.gate.is_set()
        assert env.reported == []
        assert _layers() == []

    def test_login_downloads_layers_opened_while_logged_out(self, env, monkeypatch):
        from qgis.core import QgsProject

        from plugin_dir.kumoy import session

        monkeypatch.setattr(session, "is_logged_in", lambda: False)
        layer = _layer()
        QgsProject.instance().addMapLayer(layer)
        env.wait()
        assert env.downloads == []
        assert _layers() == [layer]  # kept for the login

        monkeypatch.setattr(session, "is_logged_in", lambda: True)
        env.ui._on_session_changed()
        env.wait()
        assert env.downloads == ["r-2"]
        assert layer.width() == 64
