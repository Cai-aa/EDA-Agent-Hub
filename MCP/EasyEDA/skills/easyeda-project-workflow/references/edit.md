# Editing requests: closed in MVP

Explain that the current package is read_only. Do not call raw JS, save/reload,
page activation, third-party CLI, GUI automation or another transport to bypass
READ_ONLY_MODE. A client-supplied confirm=true does not unlock any MVP action.
Offer a read-only baseline inspection or semantic comparison instead.

Future V1 decision: MCP confirm=true will directly edit the current project,
without an independent approval service or disposable-copy-only restriction.
It must still require a valid preview_id, exact target/document binding, unchanged
baseline revision and a fully capability-probed V4.1.118+ native host. The
verification chain is save -> Barrier -> reload -> fresh readback, with dirty
state protection and same-target/revision engineering checks. These are disabled
contracts, not operations available today. Undo is not a guaranteed transaction,
and a timed-out write must not be blindly retried.
