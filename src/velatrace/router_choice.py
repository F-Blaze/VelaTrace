"""Which router the Route tab uses. Every choice feeds the same RoutingSession, so the
preview -> KiCad DRC -> Approve gate is identical; only Approve writes copper."""
from pathlib import Path
import sys

from .errors import CapabilityError
from .freerouting import Freerouting, RELEASE_URL, VERSION
from .kicad_cli import find_tool
from .vela_router import VelaRouter

DEFAULT = "vela"
# key: (name, stability). Stable means the default, release-qualified path.
ROUTERS = {
    "vela": ("Vela-routing", "stable"),
    "freerouting": (f"Freerouting {VERSION}", "experimental"),
    "krt": ("KRT 0.22.1", "experimental"),
}
KRT_NOTE = ("KRT runs on VelaTrace's benchmark fixtures only (Windows x86_64); "
            "it is not yet allowed on your boards. See docs/KRT_BENCHMARK.md.")


def unavailable_note(key: str, settings) -> str:
    """'' when the router looks usable, else one line on how to enable it. Cheap: no process is started."""
    if key == "vela":
        return ""
    if key == "freerouting":
        jar = Path(settings.freerouting_jar) if settings.freerouting_jar else None
        if jar is None or not jar.is_absolute() or not jar.is_file() or find_tool(settings.java or "java") is None:
            return (f"Needs Java 21 (Eclipse Temurin) and the unmodified freerouting-{VERSION}.jar "
                    f"({RELEASE_URL}); set both paths in Setup > Tools.")
        return ""
    if key == "krt":
        return KRT_NOTE if sys.platform == "win32" else "KRT is Windows x86_64 only. " + KRT_NOTE
    return "Unknown router."


def make_router(key: str, settings, work_directory: Path):
    """Build and verify the chosen router; CapabilityError explains what is missing."""
    if key == "vela":
        router = VelaRouter()
    elif key == "freerouting":
        if note := unavailable_note(key, settings):
            raise CapabilityError(note)
        router = Freerouting(Path(settings.freerouting_jar), settings.java or "java",
                             work_directory=work_directory)
    else:
        raise CapabilityError(unavailable_note(key, settings))
    router.check_startup()
    return router

