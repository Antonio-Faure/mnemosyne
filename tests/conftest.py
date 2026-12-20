from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from mnemosyne.browser import session as browser_session
from mnemosyne.config import AppConfig, Config


@pytest.fixture(autouse=True)
def _no_real_browser_cookie_harvest(monkeypatch):
    """Tests never talk to the developer's Chrome; fallback tests stub it."""
    monkeypatch.setenv("MNEMOSYNE_BROWSER_COOKIES", "0")
    browser_session.clear()
    yield
    browser_session.clear()


@pytest.fixture(autouse=True)
def _cdp_ready_by_default(monkeypatch):
    """Offline suite: browser activations see a ready local Chrome unless the
    test explicitly exercises the CDP-down path."""

    async def _ready(timeout_s: float = 3.0) -> bool:
        return True

    monkeypatch.setattr(browser_session, "cdp_ready", _ready)
    yield


@pytest.fixture(autouse=True)
def _isolated_source_flags(monkeypatch, tmp_path):
    """Never let the developer's ambient source flags leak into a test."""
    flags = tmp_path / "test-source-flags.json"
    flags.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("MNEMOSYNE_SOURCE_FLAGS", str(flags))
    yield


@pytest.fixture
def sources_dir(tmp_path: Path) -> Path:
    d = tmp_path / "sources"
    d.mkdir()
    (d / "gallica.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "gallica",
                "name": "Gallica (BnF)",
                "institution": "Bibliothèque nationale de France",
                "country": "FR",
                "protocol": "sru",
                "base_url": "https://example.invalid/SRU",
                "auth": "none",
                "license": "varies",
                "tags": ["national-library", "france"],
                "notes": "Bibliothèque nationale de France : presse, estampes et photographies.",
                "seeds": ["test seed"],
            }
        ),
        encoding="utf-8",
    )
    return d


@pytest.fixture
def config(tmp_path: Path, sources_dir: Path) -> Config:
    cfg = Config(
        app=AppConfig(data_dir=str(tmp_path / "data")),
        sources_dir=str(sources_dir),
    )
    cfg.root = tmp_path
    return cfg
