"""Passive official-client discovery; never execute a generic `easyeda` binary."""
from __future__ import annotations

import hashlib
import os
import platform
import shutil
from pathlib import Path
from .models import EdaError
from .settings import Settings

NAMES = {"lceda-pro": "JLCEDA Pro", "easyeda-pro": "EasyEDA Pro"}
MAC_APPS = {"EasyEDA Pro": "easyeda-pro", "LCEDA Pro": "lceda-pro", "JLCEDA Pro": "lceda-pro",
            "嘉立创EDA专业版": "lceda-pro", "嘉立创EDA(专业版)": "lceda-pro"}


def executable_product(path: Path) -> str | None:
    if platform.system() == "Darwin" and len(path.parents) >= 3:
        bundle = path.parents[2]
        if bundle.suffix == ".app" and bundle.stem in MAC_APPS:
            import plistlib
            try:
                with (bundle / "Contents/Info.plist").open("rb") as stream:
                    metadata = plistlib.load(stream)
                if metadata.get("CFBundleExecutable") == path.name:
                    return NAMES[MAC_APPS[bundle.stem]]
            except (OSError, ValueError, plistlib.InvalidFileException):
                pass
    if os.name == "nt" and path.suffix.lower() != ".exe":
        return None
    if os.name != "nt" and path.suffix:
        return None
    return NAMES.get(path.stem.lower())


def passive_build(path: Path) -> str | None:
    """Read version metadata without executing Electron (old --help may open GUI)."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        version = ctypes.WinDLL("version", use_last_error=True)
        size_fn = version.GetFileVersionInfoSizeW
        size_fn.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        size_fn.restype = wintypes.DWORD
        unused = wintypes.DWORD()
        size = size_fn(str(path), ctypes.byref(unused))
        if not size or size > 4_000_000:
            return None
        buffer = ctypes.create_string_buffer(size)
        read_fn = version.GetFileVersionInfoW
        read_fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        if not read_fn(str(path), 0, size, buffer):
            return None
        pointer = ctypes.c_void_p()
        length = wintypes.UINT()
        query_fn = version.VerQueryValueW
        query_fn.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
        if not query_fn(buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)) or length.value < 24:
            return None
        words = ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD))
        # VS_FIXEDFILEINFO: product version MS/LS at DWORD offsets 4/5.
        if words[0] != 0xFEEF04BD:
            return None
        ms, ls = words[4], words[5]
        parts = [ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF]
        return ".".join(str(part) for part in (parts[:-1] if parts[-1] == 0 else parts))
    if platform.system() == "Darwin":
        import plistlib
        try:
            with (path.parent.parent / "Info.plist").open("rb") as stream:
                info = plistlib.load(stream)
            return str(info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or "unverified")
        except (OSError, ValueError, plistlib.InvalidFileException):
            return None
    return None


def registry_candidates() -> list[tuple[Path, str | None]]:
    if os.name != "nt":
        return []
    import winreg
    results = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for key_name in (r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                         r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                with winreg.OpenKey(hive, key_name) as key:
                    for i in range(winreg.QueryInfoKey(key)[0]):
                        try:
                            with winreg.OpenKey(key, winreg.EnumKey(key, i)) as entry:
                                name = str(winreg.QueryValueEx(entry, "DisplayName")[0])
                                if not any(word in name.lower() for word in ("easyeda", "lceda", "嘉立创eda")):
                                    continue
                                location = Path(str(winreg.QueryValueEx(entry, "InstallLocation")[0]))
                                try:
                                    version = str(winreg.QueryValueEx(entry, "DisplayVersion")[0])
                                except OSError:
                                    version = None
                                for stem in NAMES:
                                    results.append((location / f"{stem}.exe", version))
                        except OSError:
                            continue
            except OSError:
                continue
    return results


def candidates() -> list[tuple[Path, str | None]]:
    found = registry_candidates()
    for stem in NAMES:
        command = shutil.which(stem)
        if command:
            found.append((Path(command), None))
    if os.name == "nt":
        for base in (os.getenv("ProgramFiles"), os.getenv("ProgramFiles(x86)"), os.getenv("LOCALAPPDATA")):
            if base:
                for stem in NAMES:
                    for directory in (stem, f"Programs/{stem}", f"{stem.title()}"):
                        found.append((Path(base) / directory / f"{stem}.exe", None))
    elif platform.system() == "Darwin":
        for base in (Path("/Applications"), Path.home() / "Applications"):
            for app, stem in MAC_APPS.items():
                contents = base / f"{app}.app/Contents"
                binary = stem
                import plistlib
                try:
                    with (contents / "Info.plist").open("rb") as stream:
                        binary = plistlib.load(stream).get("CFBundleExecutable", stem)
                    if not isinstance(binary, str) or Path(binary).name != binary:
                        continue
                except (OSError, ValueError, plistlib.InvalidFileException):
                    pass
                found.append((contents / "MacOS" / binary, None))
    else:
        for stem in NAMES:
            for base in ("/usr/bin", "/usr/local/bin", f"/opt/{stem}"):
                found.append((Path(base) / stem, None))
    return found


def detect_environment(settings: Settings) -> dict:
    if settings.cli:
        path = Path(settings.cli)
        if (str(path).startswith(("\\\\", "//")) or ".." in path.parts
                or not path.is_absolute() or not path.is_file() or not executable_product(path)):
            raise EdaError("INVALID_CLI", "EASYEDA_MCP_CLI must be an absolute official easyeda-pro/lceda-pro executable path")
        choices = [(path, None)]
    else:
        choices = candidates()
    installations = []
    seen = set()
    for path, build in choices:
        if not path.is_file() or not executable_product(path):
            continue
        canonical = path.resolve()
        if str(canonical).casefold() in seen:
            continue
        # Recheck canonical basename: a PATH shim named easyeda-pro is not trusted.
        if not executable_product(canonical):
            continue
        seen.add(str(canonical).casefold())
        digest = hashlib.sha256()
        with canonical.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        installations.append({"exe": str(canonical), "product": executable_product(canonical),
                              "build": passive_build(canonical) or build or "unverified", "exe_sha256": digest.hexdigest(),
                              "identity": "official_name_candidate_not_signature_attestation"})
    bridge_script = Path(__file__).resolve().parents[2] / "bridge" / "server.mjs"
    gateway_info = {
        "status": "unverified_v2",
        "track": "optional_read_only_compatibility",
        "recommended_primary": "native (V4.1.118+)",
        "bridge_present": bridge_script.is_file(),
        "node_detected": bool(shutil.which("node")),
        "configured_url": bool(settings.gateway_url),
        "spawn_enabled": bool(settings.gateway_spawn and settings.transport == "gateway"),
        "writes_enabled": False,
        "host_certified": False,
    }
    return {"status": "detected" if installations else "not_installed", "installations": installations,
            "platform": platform.system(), "mode": settings.mode, "gateway": "unverified_v2",
            "gateway_track": gateway_info,
            "note": "Passive discovery only; filenames are not cryptographic publisher verification"}


def select_installation(settings: Settings) -> dict:
    items = detect_environment(settings)["installations"]
    if len(items) > 1:
        raise EdaError("AMBIGUOUS_SESSION", "Multiple official client candidates; set EASYEDA_MCP_CLI")
    if not items:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Official desktop CLI is not installed")
    return items[0]
