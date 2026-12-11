# Schematic reads

Select the exact page and component identity; references can repeat on other
pages or units. Inspect_document shows supported objects and opaque coverage;
inspect_pins requires a component identity. Static pin declarations may be stale,
incomplete or absent; do not treat an empty list as a pinless device.

Native search_library/inspect_library_device may read symbol/footprint IDs,
and real symbol geometry on the measured profile. Full placement pin-pad mapping
remains unverified: do not invent a footprint or enable place_component from a
search result alone. For the two certified V1 changes load edit.md; never use raw
upstream invoke or GUI to bypass the controlled tool boundary.

Use easyeda_query_schematic_nets only for official eda.sch_Netlist. If unavailable,
report a connectivity evidence gap and use offline comparison only for static
changes. Do not derive actual connectivity from touching coordinates or labels.
For exact expectations and status semantics load review.md.
