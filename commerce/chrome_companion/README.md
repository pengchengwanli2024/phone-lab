# Phone-Lab Chrome Companion (Native Messaging)

Zero-secret browser capture extension for 1688, Ozon storefront, Amazon, Mercado Libre, and analytics overlays.

## Security Design
- Does **not** relax `commerce/server.py`'s strict loopback `Origin` checks.
- Stores **zero** API keys or bearer tokens inside Chrome.
- Writes validated public product metadata into Phone-Lab's local private state directory via Chrome Native Messaging (`com.phonelab.commerce.companion`).

## Install (macOS / Linux Chrome)
1. Open `chrome://extensions`, enable **Developer mode**, click **Load unpacked**, and select `commerce/chrome_companion/`.
2. Copy the assigned extension ID and create `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/com.phonelab.commerce.companion.json` (macOS) or `~/.config/google-chrome/NativeMessagingHosts/com.phonelab.commerce.companion.json` (Linux):
   ```json
   {
     "name": "com.phonelab.commerce.companion",
     "description": "Phone-Lab Local Commerce Companion",
     "path": "/ABSOLUTE/PATH/TO/phone-lab/commerce/chrome_companion/native_host.py",
     "type": "stdio",
     "allowed_origins": ["chrome-extension://YOUR_EXTENSION_ID/"]
   }
   ```
3. Run `chmod +x commerce/chrome_companion/native_host.py`.
