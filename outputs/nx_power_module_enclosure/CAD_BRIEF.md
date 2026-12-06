# NX PCB enclosure CAD brief

- Model: two-piece enclosure assembly for the protected 5 V / 3.3 V PCB.
- Primary CAD: STEP assembly plus separate base/lid STEP files; NX `.prt` conversions.
- Units: millimetres.
- Coordinate convention: PCB centre at XY origin, base bottom at Z=0, +Z upward.
- PCB envelope: 65 x 35 x 1.6 mm; source STEP imported from KiCad.
- Enclosure envelope: 72 x 42 x 20 mm, 5 mm plan corner radius.
- Wall/floor/top: 2.4 / 2.2 / 2.2 mm.
- Assembly: base height 8 mm, lid height 12 mm, 0.30 mm-per-side locating-lip clearance.
- PCB retention: four 6.6 mm bosses matched to actual M3 PCB-hole centres; 2.7 mm blind pilot holes.
- Lid retention: four 3.4 mm M3 clearance holes with 6.4 mm recessed heads.
- Functional openings: left/right terminal access windows crossing the enclosure seam.
- Styling: rounded body, recessed top panel, angled regulator-area vents, recessed product mark.
- Validation targets: 72 x 42 x 20 mm closed envelope; positive-volume base/lid; four aligned mounting axes; PCB enclosed without body intersection; NX-readable PRT outputs.
- Assumption: first-pass printable plastic enclosure, not yet tolerance-certified for a specific printer or injection-mould process.
