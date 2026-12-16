# Stock Entry shipments

**Create > Shipment** opens one matching active Shipment, or one unsaved Shipment for review. Only native Save
persists a new Shipment. A new or dirty Stock Entry must be saved explicitly before continuing; the action never
saves the source automatically. Finished-good mapping follows the same source-save rule.

For a draft Material Transfer marked **Ship via Shipment**, native Shipment Save checks Shipment create permission,
source read/write permission, the source state and borrowing direction, and competing active Shipments under the
Stock Entry lock. The source link is written only after the Shipment is inserted. Existing Shipment reuse requires
read permission and a matching Stock Entry reference. Duplicate or mismatched active links are refused.

Submitted-source shipment mapping, shipment submission/cancellation and transit receipt behavior are retained.
The legacy `make_shipment_from_document` API keeps its immediate-save behavior for draft Stock Entries; Desk uses
the separate unsaved `make_shipment_doc` mapper.
