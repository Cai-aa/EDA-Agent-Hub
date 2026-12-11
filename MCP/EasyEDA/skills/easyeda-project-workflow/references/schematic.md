# Schematic reads

Select the exact page and component identity; references can repeat on other
pages or units. Inspect_document shows supported objects and opaque coverage;
inspect_pins requires a component identity. Static pin declarations may be stale,
incomplete or absent; do not treat an empty list as a pinless device.

Native search_library/inspect_library_device reads real device/symbol/footprint
IDs, real symbol pin geometry, and single-part schematic `placement_eligibility`
on the measured 4.1.128 profile. Never invent a library/device UUID from memory:
always search and inspect the real library device in the same session before
previewing `place_component`, and always inspect real pins (`easyeda_inspect_pins`)
rather than guessing coordinates for `connect_pins`. For the four certified
schematic write actions load edit.md; never use raw upstream invoke or GUI to
bypass the controlled tool boundary.

Use easyeda_query_schematic_nets only for official eda.sch_Netlist. If unavailable,
report a connectivity evidence gap and use offline comparison only for static
changes. Do not derive actual connectivity from touching coordinates or labels.
For exact expectations and status semantics load review.md.
