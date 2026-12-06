"""ADS Python Addon entry point for the MCP localhost bridge."""

from typing import TYPE_CHECKING

from .bridge import start_bridge, stop_bridge

if TYPE_CHECKING:
    from keysight.ads.de.app import Addon, WindowDefinition


def setup_addon(addon: "Addon") -> None:
    """Start the localhost bridge when ADS loads the Addon."""
    start_bridge()


def shutdown_addon(addon: "Addon") -> None:
    """Stop the localhost bridge when ADS unloads the Addon."""
    stop_bridge()


def generate_menu(addon: "Addon", win_def: "WindowDefinition") -> None:
    """The bridge controls existing ADS UI actions and intentionally adds no persistent menus."""
