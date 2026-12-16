# Stock Balance

Choose **Display UOM** in Stock Balance. Each account starts with **Stock UOM** and remembers
its own last selection. A link with an explicit unit or a prepared report opens in its saved
unit without changing the viewer's preference.

- **Stock UOM** shows ledger quantities. Use **Include UOM** or **Show Alternate UOM Balance**
  in this view to compare units.
- **Purchase UOM** uses **Default Purchase Unit of Measure** on each Item. The **UOM** column
  shows the actual unit for that row. The conversion factor comes from the Item's UOMs table,
  with the variant template as a fallback. If the purchase unit is absent, matches the stock
  unit or has no valid conversion, the row stays in stock units.

For an Item with 25 Test per Box, 70 Test appears as 2.8 Box. Opening, incoming, outgoing,
balance and reserved quantities use the same conversion. Valuation rate is per displayed unit.
Monetary amounts, stock movements, permissions and warehouse or storage location grouping are
unchanged. The purchase view omits the total row when units differ. Select a single unit's
items to see the standard total row.

The preference is stored in the current user's Stock Ledger Entry settings as
`stock_balance_display_uom`. Only an explicit `display_uom` filter requests purchase units on
the server. Stock Ledger, Product Bundle Balance and warehouse balance calculations use stock units.
