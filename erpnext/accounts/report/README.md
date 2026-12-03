# Native accounting dimensions in reports

Reports filter recorded Cost Center, Department, Territory, and Sales Person values where their data source supports them. Selecting a group includes its descendants. Values within a dimension match any selection. Selections in different dimensions must all match. Rows with blank dimensions still contribute to unfiltered totals.

For companies that split only profit and loss by dimension, Profit and Loss Statement includes an **Unassigned
Dimension** column. General Ledger and the Dimension-wise Accounts Balance Report use dimensions on income
and expense rows. Balance Sheet, Trial Balance, Cash Flow, customer and supplier ledgers, and the payment view
of Sales and Purchase Register use full account balances. The coverage below describes ERPNext when that
company policy is inactive.

On receivables and Customer Ledger Summary, Posting Territory and Posting Sales Person filter ledger entries. The Customer Territory and Sales Team filters continue to filter customer records and team assignments. On other sales reports with Sales Team filters, use Posting Sales Person for the salesperson recorded on the source document.

## Coverage

| Reports | Source and supported dimensions |
| --- | --- |
| Account Balance, General Ledger, Trial Balance, Trial Balance (Simple), Trial Balance for Party, Consolidated Trial Balance, Balance Sheet, Profit and Loss Statement, Cash Flow, Consolidated Financial Statement, Custom Financial Statement, Financial Ratios, Gross and Net Profit Report, Profitability Analysis, Dimension-wise Accounts Balance Report | All four from GL postings and comparable closing balances. The dimension selector in Dimension-wise Accounts Balance Report chooses one column grouping at a time. |
| Accounts Receivable, Accounts Receivable Summary, Accounts Payable, Accounts Payable Summary, Payment Ledger, Payment Period Based On Invoice Date | All four from Payment Ledger Entry. Receivable and payable summaries also apply the selected dimensions to their GL comparison and advances. |
| Customer Ledger Summary, Supplier Ledger Summary | All four from GL Entry. |
| General and Payment Ledger Comparison, Invalid Ledger Entries, Voucher-wise Balance | All four from the applicable ledger. Voucher-wise Balance selects vouchers by matching GL rows and tests the balance of the entire voucher. |
| Sales Register, Item-wise Sales Register, Sales Invoice Trends, Sales Partners Commission, Gross Profit, Inactive Sales Items, POS Register, Sales Payment Summary, Delivered Items To Be Billed | All four from the sales source. Item-level reports use item dimensions and the header Sales Person. Registers with payments calculate opening and movement balances from their selected GL postings. |
| Purchase Register, Item-wise Purchase Register, Purchase Invoice Trends, Billed Items To Be Received, Received Items To Be Billed | Cost Center, Department, and Territory from the relevant purchase document or item. Purchase Register also supports Sales Person in its GL-backed ledger view. |
| Deferred Revenue and Expense | Cost Center, Department, and Territory from invoice items. Revenue also supports the Sales Person recorded on the sales invoice. |
| Budget Variance Report | Budget Against supports each of the four as a budgeting axis. Actuals are filtered on the selected axis. |
| Fixed Asset Register, Asset Depreciation Ledger, Asset Depreciations and Balances | Cost Center, Department, and Territory from the asset register. Accumulated depreciation and book value use the selected assets as a group. |
| Bank Clearance Summary, Cheques and Deposits Incorrectly cleared | Dimensions from the bank-related voucher or ledger rows used by each report. |
| Bank Reconciliation Statement, Share Ledger, Share Balance, Calculated Discount Mismatch, Tax Withholding Details | Use full balances, statutory records, or audit events at their original scope. Their reported facts lack a reliable allocation across these dimensions. |

Existing vouchers can contain blank dimensions. Filtered results use the recorded values for their period. Report definitions and Budget Against options are synced through ERPNext migration.

Sales and Purchase Register normally display each matching invoice once at its full document value, even when only some invoice items match. Use the register's ledger view to see debit, credit, and balance for the selected postings.
