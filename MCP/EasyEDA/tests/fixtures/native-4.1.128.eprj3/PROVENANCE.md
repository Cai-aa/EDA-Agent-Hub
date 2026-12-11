# Native format specimen

Captured on Windows from JLCEDA Pro 4.1.128.eafc08c8 in disposable hidden sessions
under TEMP/easyeda-mcp-live-test-*, never from a user-owned project.

The test design places three public system-library C25744 resistors, connects
R1 pin 2 to R2 pin 1 using actual SCH_SourcePin.getGeometry endpoints and
SCH_SourcePrimitiveWire.add (MCP_TEST), and places a PCB footprint through the
actual library reference. Native Source persistence/canvas barriers and save
produced these files. R1 has Value=13k and anchor=(110,110); R3 is disconnected at
(300,100), so the integration test can move it without rerouting.

This is a minimized/sanitized excerpt, not an untouched native project: user/client
metadata were cleared, the title block and image/blob documents were removed,
selected text values replaced, and the manifest's default title-block pointer
cleared. No customer data, account credentials or vendor runtime implementation
is included. Standard library primitive/metadata fragments remain to exercise real
symbol/footprint/device references; do not represent these as independently
licensed vendor assets or a full library distribution. Review data redistribution
rights before republishing beyond this format-test use.

Official format validate --lenient true reported zero errors on all four document
files; warnings about missing companions/legacy required fields remain documented
in docs/validation.md. The real live integration opens only temporary copies and
destroys every owned editor session in finally. Uncertified records remain opaque.
