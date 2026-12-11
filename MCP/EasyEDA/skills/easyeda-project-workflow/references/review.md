# Scoped engineering review

Collect explicit expectations from the user, approved baseline or datasheet.
Each endpoint requires page, component identity, pin number, unit and expected
net. R1.1 alone is not unique across pages or multiunit symbols.

Bind the target, inspect real devices/pins when available and request
sch_Netlist. Pass expectations to easyeda_review_design; do not supply invented
actual networks. The tool obtains actual evidence itself. Only official
eda.sch_Netlist with target/revision/coverage can authorize connectivity findings.

Per endpoint: matched, wrong_net, missing_endpoint, ambiguous_endpoint. Duplicate
candidates remain ambiguous even if labels match. Incomplete netlists never
create missing_endpoint/NC claims. A missing expectation is not a default ground.

Overall: passed, findings, check_error, incomplete, unavailable. A native check
must reference the same target/revision and complete coverage. Missing checks
make an otherwise matched review incomplete; unavailable sch_Netlist makes review
unavailable. Offline declarations can support a static diff, not a replacement
native ERC/DRC or authoritative pin match.

Optional baseline accepts a previous complete same-project/document/transport
review with identical expectation scope. Delta separates historical, introduced
and resolved findings, including individual primitives inside aggregate schematic
DRC results and semantic PCB DRC violations (stripping volatile `globalIndex`) plus
schematic-to-PCB parity findings. For native PCB bindings, `expectations` is optional:
`easyeda_review_design` evaluates `eda.pcb_Drc.checkDetailed`, cross-document
schematic-to-PCB parity (when fresh authoritative `eda.sch_Netlist` is available),
and any supplied pad expectations.
Truncated/paginated/unavailable baselines or current checks are incomplete, never a
pass. Baseline data cannot authorize editing or suppress a current error.
Vendor net="" denotes an unassigned network, not a guessed No-Connect.

Report the requested scope and remaining gaps. Passing selected expectations is
not a complete functional review, DFM pass or fabrication approval.
