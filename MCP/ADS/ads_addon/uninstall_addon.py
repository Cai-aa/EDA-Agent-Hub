"""Remove the MCP bridge Addon inside ADS or from the offline user registry."""

from addon_registry import unregister_user_addon

try:
    import keysight.ads.de.app as app
except ImportError:
    app = None


NAME = "ADS MCP Bridge"
if app is None:
    registry, removed = unregister_user_addon(NAME)
    print(f"Removed {NAME} from {registry}" if removed else f"{NAME} is not installed")
else:
    existing = app.find_addon(NAME)
    if existing is None:
        print(f"{NAME} is not installed")
    elif existing.location != app.AddonLocale.USER:
        raise RuntimeError(f"Refusing to remove non-user Addon at {existing.location}")
    else:
        app.remove_user_addon(existing)
        print(f"Removed {NAME}")
