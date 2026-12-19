"""Federated search API over every connected archive provider (live queries)."""

from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from mnemosyne.api.observatory import router as observatory_router
from mnemosyne.config import get_config
from mnemosyne.engine import Engine
from mnemosyne.logger import get_logger
from mnemosyne.models import Asset
from mnemosyne.normalize import dedup_across_sources
from mnemosyne.search_ranking import lexical_score
from mnemosyne.source_flags import active_flags, flag_summary

log = get_logger("api")


class _GZipExceptSearchStream:
    """GZip responses except the live NDJSON search stream.

    The stream must stay unbuffered: compressing it would hold chunks back
    until the compressor flushes, defeating progressive delivery.
    """

    def __init__(self, app):
        self.app = app
        self._gzip = GZipMiddleware(app, minimum_size=1024, compresslevel=6)

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path") == "/search/stream":
            await self.app(scope, receive, send)
            return
        await self._gzip(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine = Engine(get_config())
    engine.catalog.sync()
    app.state.engine = engine
    try:
        yield
    finally:
        await engine.aclose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="mnemosyne",
        version="0.1.0",
        description=(
            "Federated live search over historical image archive providers — "
            "no image copies."
        ),
        lifespan=lifespan,
    )
    # JSON boards and the built JS/CSS travel gzipped; `/search/stream` is
    # excluded so the live NDJSON stays unbuffered.
    app.add_middleware(_GZipExceptSearchStream)
    app.include_router(observatory_router)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/sources")
    async def sources() -> list[dict]:
        engine: Engine = app.state.engine
        flags = active_flags()
        return [
            {
                "id": d.id,
                "name": d.name,
                "institution": d.institution,
                "country": d.country,
                "protocol": d.protocol,
                "auth": d.auth,
                "license": d.license,
                "enabled": d.enabled,
                "tags": d.tags,
                "temporary_flag": (
                    flag_summary(d.id, flags[d.id]) if d.id in flags else None
                ),
            }
            for d in engine.catalog.list()
        ]

    @app.get("/sources/status")
    async def sources_status() -> dict:
        return app.state.engine.status()

    @app.get("/search")
    async def search(
        q: Annotated[str, Query(min_length=1, description="Free-text query")],
        source: Annotated[list[str] | None, Query(description="Restrict to source ids")] = None,
        limit: Annotated[int | None, Query(ge=1, le=100)] = None,
        year_from: Annotated[int | None, Query()] = None,
        year_to: Annotated[int | None, Query()] = None,
        license_contains: Annotated[str | None, Query()] = None,
    ) -> dict:
        engine: Engine = app.state.engine
        cfg = get_config()
        effective_limit = min(limit or cfg.api.search_max_results, cfg.api.search_max_results)
        source_names = _source_map(engine)
        done: dict = {}
        try:
            async for event in engine.search_stream(
                q,
                source_ids=source,
                limit=effective_limit,
                date_from=year_from,
                date_to=year_to,
                deadline_s=cfg.api.search_deadline_s,
            ):
                if event.get("type") == "done":
                    done = event
        except Exception as exc:  # noqa: BLE001 - turn any engine failure into a JSON 500
            log.exception("search failed: %s", exc)
            raise HTTPException(status_code=500, detail="search failed") from exc
        results = _final_results(
            list(done.get("assets") or []),
            query=q,
            year_from=year_from,
            year_to=year_to,
            license_contains=license_contains,
            limit=effective_limit,
            source_names=source_names,
        )
        return {
            "query": q,
            "count": len(results),
            "results": results,
            "elapsed_ms": int(done.get("elapsed_ms") or 0),
            "timed_out_sources": list(done.get("timed_out_sources") or []),
        }

    @app.get("/search/stream")
    async def search_stream(
        q: Annotated[str, Query(min_length=1, description="Free-text query")],
        source: Annotated[list[str] | None, Query(description="Restrict to source ids")] = None,
        limit: Annotated[int | None, Query(ge=1, le=100)] = None,
        year_from: Annotated[int | None, Query()] = None,
        year_to: Annotated[int | None, Query()] = None,
        license_contains: Annotated[str | None, Query()] = None,
    ) -> StreamingResponse:
        engine: Engine = app.state.engine
        cfg = get_config()
        effective_limit = min(limit or cfg.api.search_max_results, cfg.api.search_max_results)
        source_names = _source_map(engine)

        async def events():
            started = time.monotonic()
            accumulated: list[Asset] = []
            done: dict | None = None
            try:
                async for event in engine.search_stream(
                    q,
                    source_ids=source,
                    limit=effective_limit,
                    date_from=year_from,
                    date_to=year_to,
                    deadline_s=cfg.api.search_deadline_s,
                ):
                    if event.get("type") == "batch":
                        assets = list(event.get("assets") or [])
                        if not assets:
                            continue
                        accumulated.extend(assets)
                        source_id = str(event.get("source_id") or assets[0].source_id)
                        results = _batch_results(
                            assets,
                            query=q,
                            source_id=source_id,
                            year_from=year_from,
                            year_to=year_to,
                            license_contains=license_contains,
                            source_names=source_names,
                        )
                        if not results:
                            continue
                        yield _ndjson(
                            {
                                "type": "batch",
                                "source_id": source_id,
                                "results": results,
                                "elapsed_ms": int(event.get("elapsed_ms") or 0),
                            }
                        )
                    elif event.get("type") == "done":
                        done = event
                elapsed_ms = int((time.monotonic() - started) * 1000)
                done_event = done or {
                    "assets": accumulated,
                    "timed_out_sources": [],
                    "elapsed_ms": elapsed_ms,
                }
                results = _final_results(
                    list(done_event.get("assets") or accumulated),
                    query=q,
                    year_from=year_from,
                    year_to=year_to,
                    license_contains=license_contains,
                    limit=effective_limit,
                    source_names=source_names,
                )
                done_elapsed = done_event.get("elapsed_ms")
                if done_elapsed is None:
                    done_elapsed = elapsed_ms
                yield _ndjson(
                    {
                        "type": "done",
                        "query": q,
                        "count": len(results),
                        "results": results,
                        "elapsed_ms": int(done_elapsed),
                        "timed_out_sources": list(
                            done_event.get("timed_out_sources") or []
                        ),
                    }
                )
            except Exception as exc:  # noqa: BLE001 - stream errors become a clean done
                log.exception("search stream failed: %s", exc)
                elapsed_ms = int((time.monotonic() - started) * 1000)
                yield _ndjson(
                    {
                        "type": "done",
                        "query": q,
                        "count": 0,
                        "results": [],
                        "elapsed_ms": elapsed_ms,
                        "timed_out_sources": [],
                    }
                )

        return StreamingResponse(events(), media_type="application/x-ndjson")

    @app.get("/history")
    async def history(top: Annotated[int, Query(ge=1, le=100)] = 15) -> dict:
        from mnemosyne.browser.history import read_history

        engine: Engine = app.state.engine
        path = engine.config.data_path / "chrome-profile" / "Default" / "History"
        return read_history(path, top=top)

    @app.get("/explorer", include_in_schema=False)
    async def explorer() -> FileResponse:
        """The public search page: one field, live results, links to the sources."""
        path = _search_page_path()
        if path is None:
            raise HTTPException(status_code=404, detail="page de recherche introuvable")
        return FileResponse(path, media_type="text/html")

    _mount_frontend(app)
    return app


def _search_page_path():
    """Locate `web/search.html` in the repo, the container mount, or a custom path."""
    import os
    from pathlib import Path

    candidates: list[Path] = []
    if os.environ.get("MNEMOSYNE_SEARCH_PAGE"):
        candidates.append(Path(os.environ["MNEMOSYNE_SEARCH_PAGE"]))
    try:
        candidates.append(Path(get_config().root) / "web" / "search.html")
    except Exception:  # noqa: BLE001 - config is optional for the API module
        pass
    candidates.append(Path("/repo/web/search.html"))
    candidates.append(Path(__file__).resolve().parents[3] / "web" / "search.html")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _mount_frontend(app: FastAPI) -> None:
    """Serve the built observatory SPA at `/` when it exists.

    Candidates, first match wins: `MNEMOSYNE_WEB_DIST`, the repo's `web/dist`,
    the container mount (`/repo/web/dist`), then the package-relative path.
    """
    import os
    from pathlib import Path

    candidates: list[Path] = []
    if os.environ.get("MNEMOSYNE_WEB_DIST"):
        candidates.append(Path(os.environ["MNEMOSYNE_WEB_DIST"]))
    try:
        candidates.append(Path(get_config().root) / "web" / "dist")
    except Exception:  # noqa: BLE001 - config is optional for the API module
        pass
    candidates.append(Path("/repo/web/dist"))
    candidates.append(Path(__file__).resolve().parents[3] / "web" / "dist")
    for candidate in candidates:
        if candidate.is_dir():
            app.mount("/", StaticFiles(directory=str(candidate), html=True), name="web")
            log.info("observatory frontend: %s", candidate)
            return


def _apply_filters(
    assets: list[Asset],
    year_from: int | None,
    year_to: int | None,
    license_contains: str | None,
) -> list[Asset]:
    out = assets
    if year_from is not None:
        out = [a for a in out if a.year is not None and a.year >= year_from]
    if year_to is not None:
        out = [a for a in out if a.year is not None and a.year <= year_to]
    if license_contains:
        needle = license_contains.lower()
        out = [a for a in out if needle in (a.license or "").lower()]
    return out


def _serialize(asset: Asset) -> dict:
    return {"provenance": asset.provenance(), **asset.model_dump()}


def _source_map(engine: Engine) -> dict[str, object]:
    """Catalog descriptors keyed by source id (or an empty map if unavailable)."""
    try:
        descriptors = engine.catalog.list()
    except Exception:  # noqa: BLE001 - source metadata is best-effort
        return {}
    return {
        (d["id"] if isinstance(d, dict) else d.id): d
        for d in descriptors
    }


def _source_field(entry: object, key: str, default=None):
    if entry is None:
        return default
    if isinstance(entry, dict):
        return entry.get(key, default)
    return getattr(entry, key, default)


def _source_label(entry: object, source_id: str) -> str:
    if isinstance(entry, str):
        return entry or source_id
    return str(_source_field(entry, "name", None) or source_id)


def _source_priority(entry: object) -> int:
    value = _source_field(entry, "priority", 100)
    return int(value) if value is not None else 100


def _sort_scored(
    assets: list[Asset],
    *,
    query: str,
    year_from: int | None,
    year_to: int | None,
    source_names: dict[str, object],
) -> list[tuple[Asset, float]]:
    scored = [
        (
            asset,
            lexical_score(query, asset, date_from=year_from, date_to=year_to),
        )
        for asset in assets
    ]
    scored.sort(
        key=lambda item: (
            -item[1],
            -_source_priority(source_names.get(item[0].source_id)),
            item[0].source_id,
            item[0].id,
        )
    )
    return scored


def _result_payload(
    asset: Asset,
    *,
    query: str,
    source_name: str,
    year_from: int | None,
    year_to: int | None,
) -> dict:
    payload = _serialize(asset)
    score = lexical_score(query, asset, date_from=year_from, date_to=year_to)
    payload["score"] = round(float(score), 4)
    payload["source_name"] = source_name or asset.source_id
    return payload


def _batch_results(
    assets: list[Asset],
    *,
    query: str,
    source_id: str,
    year_from: int | None,
    year_to: int | None,
    license_contains: str | None,
    source_names: dict[str, object],
) -> list[dict]:
    filtered = _apply_filters(assets, year_from, year_to, license_contains)
    scored = _sort_scored(
        filtered,
        query=query,
        year_from=year_from,
        year_to=year_to,
        source_names=source_names,
    )
    source_name = _source_label(source_names.get(source_id), source_id)
    return [
        _result_payload(
            asset,
            query=query,
            source_name=source_name,
            year_from=year_from,
            year_to=year_to,
        )
        for asset, _score in scored
    ]


def _final_results(
    assets: list[Asset],
    *,
    query: str,
    year_from: int | None,
    year_to: int | None,
    license_contains: str | None,
    limit: int,
    source_names: dict[str, object],
) -> list[dict]:
    filtered = _apply_filters(list(assets), year_from, year_to, license_contains)
    scored = _sort_scored(
        filtered,
        query=query,
        year_from=year_from,
        year_to=year_to,
        source_names=source_names,
    )
    ordered = [asset for asset, _score in scored]
    deduped = dedup_across_sources(ordered)
    return [
        _result_payload(
            asset,
            query=query,
            source_name=_source_label(source_names.get(asset.source_id), asset.source_id),
            year_from=year_from,
            year_to=year_to,
        )
        for asset in deduped[:limit]
    ]


def _ndjson(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False) + "\n"


app = create_app()
