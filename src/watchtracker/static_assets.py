"""Compression only for public bundled text; authenticated API bodies are untouched."""

from __future__ import annotations

import asyncio
import gzip
from functools import lru_cache
from pathlib import Path

from starlette.responses import Response
from starlette.staticfiles import StaticFiles


@lru_cache(maxsize=32)
def _compressed(path: str, modified_ns: int, size: int) -> bytes:
    return gzip.compress(Path(path).read_bytes(), compresslevel=6, mtime=0)


class AssetFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code not in {200, 304} or Path(path).suffix not in {
            ".js",
            ".css",
            ".svg",
        }:
            return response
        response.headers["Vary"] = "Accept-Encoding"
        if response.status_code == 304:
            return response
        accepted = dict(scope["headers"]).get(b"accept-encoding", b"").decode("latin-1")
        gzip_allowed = any(
            part.split(";")[0].strip() == "gzip"
            and not any(
                item.strip().startswith("q=") and float(item.strip()[2:]) == 0
                for item in part.split(";")[1:]
                if item.strip()[2:].replace(".", "", 1).isdigit()
            )
            for part in accepted.split(",")
        )
        full, stat = self.lookup_path(path)
        if not gzip_allowed or stat is None or not 1024 <= stat.st_size <= 2 * 1024 * 1024:
            return response
        packed = await asyncio.to_thread(_compressed, full, stat.st_mtime_ns, stat.st_size)
        headers = dict(response.headers)
        headers["content-encoding"] = "gzip"
        headers["content-length"] = str(len(packed))
        headers["etag"] = "W/" + headers["etag"].removeprefix("W/")
        return Response(b"" if scope["method"] == "HEAD" else packed, headers=headers)
