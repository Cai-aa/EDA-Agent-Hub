"""Install the MCP bridge Addon inside ADS or into the offline user registry."""

from pathlib import Path
import json
import secrets

from addon_registry import register_user_addon

try:
    import keysight.ads.de.app as app
except ImportError:
    app = None


NAME = "ADS MCP Bridge"
PACKAGE_ROOT = Path(__file__).resolve().parent.parent
STARTUP_FILE = PACKAGE_ROOT / "ads_addon" / "ads_mcp_addon" / "__init__.py"
CONFIG_PATH = PACKAGE_ROOT / ".runtime" / "bridge_config.json"

if not CONFIG_PATH.is_file():
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(
            {
                "host": "127.0.0.1",
                "port": 48326,
                "token": secrets.token_hex(32),
                "workspace_root": str(PACKAGE_ROOT / "workspace"),
                "timeout": 60,
                "max_message_bytes": 16 * 1024 * 1024,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

if app is None:
    registry = register_user_addon(NAME, STARTUP_FILE)
    print(f"Registered and enabled {NAME} for the next ADS startup: {STARTUP_FILE}")
    print(f"User Addon registry: {registry}")
else:
    existing = app.find_addon(NAME)
    if existing is not None and existing.location == app.AddonLocale.USER:
        app.remove_user_addon(existing)
    addon = app.Addon(NAME, str(STARTUP_FILE), enabled=True, location=app.AddonLocale.USER)
    app.add_user_addon(addon)
    print(f"Installed and enabled {NAME}: {STARTUP_FILE}")
print(f"Shared bridge configuration: {CONFIG_PATH}")
