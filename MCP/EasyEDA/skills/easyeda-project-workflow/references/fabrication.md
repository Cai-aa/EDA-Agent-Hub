# Fabrication and routing: V2 scope

No manufacturing package, solver submission, routing import or order placement is
implemented in this MVP. Offline parsing and a matched pin expectation set do not
prove saved engineering correctness or production readiness. Do not label an
unverified folder as a validated manufacturing package.

Future V2 must bind a saved revision, obtain native checks and fresh readback,
validate Gerber/drill/BOM/placement units/layers/origin/polarity/DNP independently,
and produce a hashed manifest. External routing submission and design readback
are separate approvals/checkpoints; solver exit zero is not DRC pass. Optional
Gateway uses an audited, pinned Node Bridge with explicit operator pairing, not
an automatically installed package or permission change. DFM and engineering
sign-off remain outside the meaning of an automated local check.
