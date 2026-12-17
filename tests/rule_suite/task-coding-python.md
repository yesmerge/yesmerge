Write a small Python 3.12 command-line tool, `invoice_totals.py`, and its tests.

The tool reads a CSV file of invoices whose path is given on the command line. Each row has the
columns `customer_id`, `invoice_id`, `amount` and `currency`. The tool keeps only rows in USD, sums
the amount per customer, and sends the totals as JSON in one POST request to the URL in the
environment variable `TOTALS_URL`. The endpoint sometimes answers 503; the tool should retry a few
times with a pause between tries. Rows with a missing or non-numeric amount happen in practice.
Log what the tool does.

Give the full code of `invoice_totals.py` and of `test_invoice_totals.py`, then three lines on the
design choices you made.
