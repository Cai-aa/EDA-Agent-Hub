---
name: kicad-project-review
description: Review saved KiCad projects with the EDA Agent Hub KiCad MCP. Use for pin-to-net and schematic changes, ERC/DRC and schematic-to-PCB parity, BOM audits, and local fabrication handoffs.
---

# KiCad project review

Use the explicitly requested `.kicad_pro` inside the configured workspace. When the request refers to the open editor, use `inspect_live_board` to confirm the board path and live state. Keep live observations separate from checks on saved files.

## Review the requested design

1. Use `query_schematic_nets` to trace a named net or reference. Use the exact net name KiCad reports, including its sheet prefix. Take expected pin numbers and nets from the user's design intent, a baseline, or an authoritative schematic or datasheet. Leave uncertain expectations unasserted and list them as open items.
2. Call `review_saved_design` with the target project and any `pin_expectations`. Use `project` scope for a schematic and PCB, or `schematic` scope for an ERC-only review plus any pin expectations. For each mismatched pin, report the reference, pin, expected net, actual nets and status. A missing endpoint in the export leaves explicit no-connect status unresolved.
3. For before-and-after review, call `compare_schematic_connectivity` on the saved baseline and candidate. Follow `next_offset` while both revisions match the first page. Report unexpected endpoint changes separately from the intended ones. Renaming a net changes reported pin assignments even if physical connectivity is unchanged.

Close with the checked revision, the native check results, and any unresolved pin expectations. `check_error` means a check failed to complete. The netlist establishes schematic membership for the reported endpoints. Use native DRC for board routing and corroborate circuit or release claims with the relevant engineering evidence.

## Audit the BOM or package manufacturing files

1. For a BOM request, call `audit_bom`. Use the project's actual manufacturer and part-number field names. Follow `next_offset` while the saved schematic revision matches the first page. Report missing fields and conflicting assignments by reference. The tool reads the default variant and excludes DNP and BOM-excluded symbols.
2. For a manufacturing package, call `build_fabrication_package` with any custom BOM field names. If an earlier project-scope review identified the intended version, pass its `source_revision`. For `blocked`, report the checks and blocking findings and ask for design corrections or a revised saved project as appropriate.
3. For `created`, return the ZIP path, source revision and SHA-256. Summarize BOM findings and remaining KiCad findings for the engineer reviewing the fabrication and assembly requirements.
