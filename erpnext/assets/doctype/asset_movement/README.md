# Asset Movement (Connect Diagnostics fork)

## Row fields by purpose (UX WP9, 19 Nov 2026)

What a purpose shows is what it stores (`asset_movement.js` `MOVEMENT_FIELDS_BY_PURPOSE`, the `depends_on` of
`asset_movement_item.json`, `AssetMovement.clear_hidden_fields`):

| Purpose | Row fields |
|---|---|
| Transfer, Transfer and Issue | Source and Target Location, From Employee, To Employee |
| Receipt | Source Location (where the asset was, read only), Target Location, From Employee, To Employee |
| Issue | From Employee, To Employee (no location) |
| Reassignment | From / To Employee, Change Custodian, Change Department, Source / Target Department (no location) |

- Changing the purpose on the form empties the locations the new purpose hides and the Reassignment choices, and
  brings the asset's current location back when the new purpose shows the source again.
- The server clears the same fields on save: an Issue or a Reassignment stores no Source or Target Location, so a
  place typed under an earlier purpose never becomes the Asset's location (the latest movement's target is read as
  the Asset's place); outside a Reassignment Change Custodian / Change Department are 0 and Target Department empty.
- From Employee is the custodian the system writes from the Asset on every purpose, so it is shown on every purpose
  (read only except Transfer and Issue); a Receipt keeps its Source Location (the employee return of the app reads
  both).
- A legacy Service Equipment row with no Asset and the rows of a borrowing (written by `borrowing_core`) keep their
  original fields. Adding a service reference to an Asset row cannot bypass the purpose checks.

## Department history

When the Asset register policy is enabled, a submitted Reassignment with Change Department is the dated transfer
record used for depreciation. A change of custodian alone does not transfer the Department. An explicit clear leaves
later periods on hold. Cancelling the first transfer restores its source or the recorded initial Department if the
source was blank. The initial effective date still applies to earlier periods. Posted ledger entries retain the
Department recorded when they were submitted.
