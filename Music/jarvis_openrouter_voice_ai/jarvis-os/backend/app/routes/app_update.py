from __future__ import annotations

import json
import socket
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from ..config import Settings, get_settings
from ..security import require_device

# Only a paired device holding the backend token may read the update manifest
# or download the APK.
router = APIRouter(tags=["app"], dependencies=[Depends(require_device)])

DEFAULT_RELEASES_DIR = Path(__file__).resolve().parents[2] / "releases"
APK_MEDIA_TYPE = "application/vnd.android.package-archive"
DEFAULT_APK_NAME = "app-debug.apk"


def releases_dir(settings: Settings) -> Path:
    """Directory the PC publisher writes APKs + latest.json into."""
    raw = (settings.updates_dir or "").strip()
    return Path(raw).expanduser().resolve() if raw else DEFAULT_RELEASES_DIR


def _read_latest(settings: Settings) -> dict | None:
    directory = releases_dir(settings)
    meta_path = directory / "latest.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    apk_name = str(meta.get("apk") or DEFAULT_APK_NAME)
    if not apk_name or Path(apk_name).name != apk_name:
        return None
    apk_path = (directory / apk_name).resolve()
    # The metadata file is written by the local publisher, but never trust a
    # name that could escape the releases directory.
    if apk_path.parent != directory or not apk_path.is_file():
        return None
    meta["_apk_path"] = apk_path
    return meta


def _local_ipv4_addresses() -> list[str]:
    """Best-effort LAN addresses so the phone can download over Wi-Fi first."""
    addresses: list[str] = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # UDP connect sends no packet; it only selects the outbound interface.
            probe.connect(("10.255.255.255", 1))
            primary = probe.getsockname()[0]
            if primary and not primary.startswith("127."):
                addresses.append(primary)
        finally:
            probe.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in addresses:
                addresses.append(ip)
    except OSError:
        pass
    return addresses


@router.get("/v1/app/latest")
async def app_latest(
    version_code: int = Query(default=0, alias="versionCode", ge=0),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Latest published Android build; `version_code` is the phone's build."""
    meta = _read_latest(settings)
    if meta is None:
        return {
            "available": False,
            "version_code": 0,
            "version_name": "",
            "size_bytes": 0,
            "sha256": "",
            "notes": "",
            "built_at": "",
            "download_path": "/v1/app/apk",
            "lan_urls": [],
        }
    try:
        latest_code = int(meta.get("versionCode") or 0)
        size_bytes = int(meta.get("sizeBytes") or meta["_apk_path"].stat().st_size)
    except (TypeError, ValueError, KeyError, OSError):
        return {
            "available": False,
            "version_code": 0,
            "version_name": "",
            "size_bytes": 0,
            "sha256": "",
            "notes": "",
            "built_at": "",
            "download_path": "/v1/app/apk",
            "lan_urls": [],
        }
    port = int(settings.updates_lan_port or 8000)
    lan_urls = (
        [f"http://{ip}:{port}/v1/app/apk" for ip in _local_ipv4_addresses()]
        if settings.updates_lan_urls_enabled
        else []
    )
    return {
        "available": latest_code > version_code,
        "version_code": latest_code,
        "version_name": str(meta.get("versionName") or ""),
        "size_bytes": size_bytes,
        "sha256": str(meta.get("sha256") or ""),
        "notes": str(meta.get("notes") or ""),
        "built_at": str(meta.get("builtAt") or ""),
        "download_path": "/v1/app/apk",
        "lan_urls": lan_urls,
    }


@router.get("/v1/app/apk")
async def app_apk(settings: Settings = Depends(get_settings)) -> FileResponse:
    meta = _read_latest(settings)
    if meta is None:
        raise HTTPException(status_code=404, detail="No app update has been published yet")
    path: Path = meta["_apk_path"]
    version = str(meta.get("versionName") or meta.get("versionCode") or "update")
    safe_version = "".join(ch for ch in version if ch.isalnum() or ch in "._-") or "update"
    return FileResponse(
        path,
        media_type=APK_MEDIA_TYPE,
        filename=f"jarvis-{safe_version}.apk",
        headers={"Cache-Control": "no-store"},
    )
