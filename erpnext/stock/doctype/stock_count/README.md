Stock Count records all system quantities, counted quantities and differences in the Item's Stock UOM.
The Stock UOM is shown on each row, including existing counts.

Open a row in the **Counting** table and use its **Count in UOM** section. Enter a quantity and unit, then use
**Additional Quantity** and **Additional UOM** for a second unit. **Apply Count** replaces the row's Counted Qty
with the total and clears these input fields. For example, with Bottle = 720 Tests, two bottles plus three Tests
set Counted Qty to 1,443 Tests. Save the Stock Count after applying the total.

You can also enter the total directly in Stock UOM or use the header **Count in UOM** action to add one unit at a time.

Each barcode scan adds one Stock UOM. Count packaged goods through Count in UOM.
Serial numbers must have total counts of zero or one. Whole-number stock UOMs reject fractional totals.
Batch and storage-location rows remain separate; choose the matching row before applying a count.

## Lost Storage Location

A Monthly count excludes stock already in a Lost Storage Location from its snapshot. Shortages move to the item-compatible
Lost location in the counted warehouse, keeping the stock in that warehouse while separating it from ordinary stock. If
the counted warehouse has no Lost location, the count falls back to an active Lost Warehouse and optional Holding location.
The fields `lost_warehouse` and `lost_storage_location` retain the legacy destination where one was already selected. They
were named `quarantine_warehouse` / `quarantine_storage_location` before, although they never held a quarantine; the
pre-model-sync patch `v16_0/rename_stock_count_lost_fields` renames them. The count never receives a surplus (11 Nov
2026): the Found fields (`found_warehouse`, `found_stock_entry`, `found_transfer_entry`) and the code that made the FOUND
receipt, the transfer back from Lost and the recount (`handle_surplus`, `make_recount`, `make_found_receipt`,
`make_found_transfer`, `take_back_from_lost`, `lost_balance`, `found_valuation_rate`, `get_found_warehouse`) are
deleted. The surplus stays on the approved count and is listed by the app's report Stock Count Surplus.
