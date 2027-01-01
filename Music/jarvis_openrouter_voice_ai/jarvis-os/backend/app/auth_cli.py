"""Server-side auth administration for the single-user J.A.R.V.I.S. backend.

Run on the host/container where the auth registry lives, e.g.:
    python -m app.auth_cli create-pair-code
    docker compose exec backend python -m app.auth_cli create-pair-code
    python -m app.auth_cli list-devices
    python -m app.auth_cli revoke-device dev_...
"""

from __future__ import annotations

import argparse
import json
import sys

from .auth import get_auth_store, iso_time
from .config import get_settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="J.A.R.V.I.S. auth registry administration")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-pair-code", help="Mint a short-lived single-use device pairing code")
    create.add_argument("--ttl", type=int, default=None, help="Validity in seconds (30-3600)")
    create.add_argument("--json", action="store_true", help="Machine-readable output")

    sub.add_parser("list-devices", help="List registered devices without secrets")
    revoke = sub.add_parser("revoke-device", help="Revoke a device and all its tokens/sessions")
    revoke.add_argument("device_id")

    args = parser.parse_args(argv)
    settings = get_settings()
    store = get_auth_store(settings)

    if args.command == "create-pair-code":
        ttl = args.ttl if args.ttl is not None else settings.pairing_code_ttl_seconds
        ttl = max(30, min(3600, int(ttl)))
        pairing = store.create_pairing_code(ttl)
        if args.json:
            print(json.dumps({"code": pairing.code, "expires_in": pairing.ttl_seconds, "expires_at": iso_time(pairing.expires_at)}))
        else:
            print(f"Pairing code: {pairing.code}")
            print(f"Expires in:   {pairing.ttl_seconds}s ({iso_time(pairing.expires_at)})")
            print("Single use. Enter it in J.A.R.V.I.S. Android Settings -> Pair device.")
        return 0

    if args.command == "list-devices":
        devices = store.list_devices()
        for device in devices:
            print(
                f"{device['device_id']}  active={device['active']}  "
                f"name={device.get('name') or ''!r}  platform={device.get('platform') or ''}  "
                f"last_seen={iso_time(device.get('last_seen_at'))}"
            )
        if not devices:
            print("No registered devices.")
        return 0

    if args.command == "revoke-device":
        if not store.revoke_device(args.device_id):
            print(f"Unknown device: {args.device_id}", file=sys.stderr)
            return 1
        print(f"Revoked {args.device_id} and all its access/refresh tokens and sessions.")
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
