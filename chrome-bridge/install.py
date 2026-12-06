#!/usr/bin/env python3
"""Install the Agy Chrome Bridge for this Windows user (safe to run again, e.g. after restoring a backup):
  1. give the extension a fixed ID (manifest "key"; the key pair is generated once, private half not kept),
  2. write the native host manifest + launcher with this machine's paths,
  3. register the host under HKCU\\Software\\Google\\Chrome\\NativeMessagingHosts\\agy.chrome.bridge.
Then load the extension once: chrome://extensions -> Developer mode -> Load unpacked -> the "extension" folder.
"""
import base64
import hashlib
import json
import sys
import winreg
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXT, HOST = HERE / "extension", HERE / "host"
NAME = "agy.chrome.bridge"
manifest_path = EXT / "manifest.json"
manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
if not manifest.get("key"):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    pub = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
    der = pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    manifest["key"] = base64.b64encode(der).decode()
manifest.update({
    "manifest_version": 3,
    "name": "Agy Chrome Bridge",
    "version": "1.1.0",
    "description": "Lets the local Antigravity agent (agy-computer-use) work in this Chrome's tabs without "
                   "the mouse or keyboard. Talks only to the native host agy.chrome.bridge on this PC.",
    "icons": {"16": "icons/icon16.png", "48": "icons/icon48.png", "128": "icons/icon128.png"},
    "permissions": ["debugger", "tabs", "nativeMessaging", "alarms", "storage", "downloads"],
    "background": {"service_worker": "background.js"},
})
manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
der = base64.b64decode(manifest["key"])
ext_id = "".join("abcdefghijklmnop"[int(c, 16)] for c in hashlib.sha256(der).hexdigest()[:32])

bat = HOST / "agy_chrome_host.bat"
bat.write_text(f'@echo off\r\n"{sys.executable}" -u "%~dp0agy_chrome_host.py" %*\r\n', encoding="ascii")
host_manifest = HOST / f"{NAME}.json"
host_manifest.write_text(json.dumps({
    "name": NAME, "description": "Agy Chrome Bridge host", "path": str(bat), "type": "stdio",
    "allowed_origins": [f"chrome-extension://{ext_id}/"]}, indent=2), encoding="utf-8")
for reg_path in (
    rf"Software\Google\Chrome\NativeMessagingHosts\{NAME}",
    rf"Software\Microsoft\Edge\NativeMessagingHosts\{NAME}",
):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, reg_path) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, str(host_manifest))
print(f"extension id: {ext_id}\nload unpacked from: {EXT}\nhost manifest: {host_manifest}")
