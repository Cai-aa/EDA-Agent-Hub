# PCB read-only inspection

Bind the exact PCB document and inspect objects/opaque records. Retain the source,
revision, explicit coordinate unit, origin and axis. mm/mil/in can normalize to
mm; raw scale and unknown origin/direction cannot be guessed from a screenshot.
Preserve unit/pad/component scope when matching endpoints or comparing layouts.

The measured native adapter currently refuses PCB engineering reads; use explicit
offline saved-record coverage instead, never a schematic API on a PCB binding.
Keyed PAD_NET declarations are parsed; other unknown PCB content stays opaque.
The package does not move footprints, draw tracks, pour copper, synchronize schematics,
run a solver, save/reload or export manufacturing files. An offline PAD net is a
static declaration, not verified board connectivity. Native check unavailable
means unavailable, not a clean DRC. Do not use GUI editing as a missing-API fallback.
