# Phone-Lab Chrome Companion (Native Messaging)

Zero-secret MV3 browser capture extension (`v0.2.0`) for 1688, Ozon, Amazon (NA/EU/ME), Mercado Libre (LATAM), and analytics overlays (MoLA / MPSTATS / SellerSprite / Helium 10).

## Security Design
- Does **not** relax `commerce/server.py`'s strict loopback `Origin` checks.
- Stores **zero** API keys, cookies, or bearer tokens inside Chrome (`host_permissions` limited strictly to supported e-commerce & analytics domains; zero `<all_urls>` or `cookies` permissions).
- Writes validated, SHA-256-sealed public product metadata (`0600` permissions) into Phone-Lab's local private state directory via Chrome Native Messaging (`com.phonelab.commerce.companion`).

## Quickstart (macOS / Linux)

### 1. Load Unpacked Extension
1. Open `chrome://extensions` (or `brave://extensions`, `edge://extensions`).
2. Enable **Developer mode**, click **Load unpacked**, and select `commerce/chrome_companion/`.
3. Copy the 32-character lowercase (`a-p`) **Extension ID** shown on the card.

### 2. Verify Native Host Round-Trip (Isolated Self-Test)
Run the built-in self-test before installing. It spawns `native_host.py` in a temporary `COMMERCE_STATE` directory, verifies 4-byte Native Messaging framing, `0600` permissions, and `ChromeCompanionBridge` SHA-256 integrity, then deletes the temporary directory without touching `.commerce-state/`:

```bash
python3 commerce/chrome_companion/install_native_host.py --self-test
# Machine-readable JSON output:
python3 commerce/chrome_companion/install_native_host.py --self-test --json
```

### 3. Preview & Install Native Messaging Host (One Command)
Preview the exact manifest and target path without modifying files (`--dry-run`):

```bash
python3 commerce/chrome_companion/install_native_host.py \
  --extension-id <32_CHAR_EXTENSION_ID> \
  --browser chrome \
  --dry-run
```

Install the manifest (`0600` permissions, symlink-safe atomic write) and ensure `native_host.py` is executable (`0755`):

```bash
python3 commerce/chrome_companion/install_native_host.py \
  --extension-id <32_CHAR_EXTENSION_ID> \
  --browser chrome
```

Supported `--browser` targets on macOS and Linux: `chrome` (default), `chromium`, `brave`, `edge`.
For custom/sandboxed paths, pass `--manifest-dir /path/to/NativeMessagingHosts`.

### 4. Uninstall
Remove only `com.phonelab.commerce.companion.json` (idempotent if already absent):

```bash
python3 commerce/chrome_companion/install_native_host.py --uninstall --browser chrome
```
