# Sales Billing payments

A submitted, open Sales Billing with a positive balance offers **Create → Payment Entry** to users who can
create Payment Entries. It opens one unsaved native receipt for the billing's invoices. Review the bank details,
amount and withholding before saving and following the Payment Entry workflow.

The mapper reloads the billing and every invoice, checks read/create permission and uses current outstanding
balances. Paid invoices are omitted; credit notes offset the receipt. Invoices must share company, customer,
branch, invoice currency, payment accounts and accounting dimensions. An invalid or nonpositive net balance is
refused. Nothing is inserted or submitted by this action.

Use the same native Payment Entry action for each receipt when splitting payment modes. Each document stays unsaved
until the user saves it. The former Create Multi-Payments dialog, which saved drafts immediately, has been removed;
its server API remains available to existing integrations.
