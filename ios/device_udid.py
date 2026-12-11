#!/usr/bin/env python3
"""Resolve one connected physical iPhone without storing its identifier in source."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys


def main() -> int:
    configured = os.environ.get("IOS_UDID", "").strip()
    if configured:
        if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", configured):
            raise ValueError("invalid IOS_UDID")
        print(configured)
        return 0

    xcode = Path(os.environ.get("IOS_XCODE", "/Applications/Xcode.app/Contents/Developer"))
    xcrun = os.environ.get("IOS_XCRUN", "/opt/homebrew/bin/xcrun")
    environment = {**os.environ, "DEVELOPER_DIR": str(xcode)}
    completed = subprocess.run(
        [xcrun, "devicectl", "list", "devices", "--json-output", "-"],
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )
    if completed.returncode:
        raise ValueError("devicectl_unavailable")
    data = json.loads(completed.stdout)
    wanted_name = os.environ.get("IOS_DEVICE_NAME", "").strip()
    matches = []
    for row in data.get("result", {}).get("devices", []):
        hardware = row.get("hardwareProperties") or {}
        connection = row.get("connectionProperties") or {}
        device = row.get("deviceProperties") or {}
        if hardware.get("reality") != "physical":
            continue
        if connection.get("pairingState") != "paired":
            continue
        tunnel = connection.get("tunnelState")
        wired_ready = connection.get("transportType") == "wired" and tunnel != "unavailable"
        if tunnel not in ("connected", "available") and not wired_ready:
            continue
        if wanted_name and device.get("name") != wanted_name:
            continue
        udid = str(hardware.get("udid") or "")
        if re.fullmatch(r"[A-Za-z0-9-]{8,64}", udid):
            matches.append(udid)
    if len(matches) != 1:
        raise ValueError("iphone_selection_required" if matches else "iphone_not_connected")
    print(matches[0])
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        print(str(error) if isinstance(error, ValueError) else "iphone_discovery_failed", file=sys.stderr)
        raise SystemExit(1) from None
