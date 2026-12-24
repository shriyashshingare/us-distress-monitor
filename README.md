# US Distress Monitor

A screen of distressed US-listed companies, built from SEC EDGAR filings, XBRL financials and news.
Live at https://us-distress-monitor.fulcrumradar.com/

This is a static website: `index.html` plus JSON data files, served by GitHub Pages
(Settings → Pages → Deploy from a branch → main → / (root)). The page header shows when the data was last updated.

## What is in the data files

| File | Holds |
|---|---|
| `companies.json` | Every company on the screen: stage, reasons, debt, cash, earnings, ratios |
| `quarters.json`, `annual.json`, `maturities.json` | History for flagged companies |
| `events.json`, `news.json`, `sectors.json` | Filing red flags, headlines, sector totals |
| `debt_book.json` | Each company's debt lines, read from its own balance sheet |
| `wall_listed.json` | Debt wall: repayment schedules of listed companies |
| `wall_private.json` | Debt wall: loans held by private credit funds |
| `wall_events.json` | Debt wall: bankruptcies by month, debt deals, AI borrowing |
| `st_NN`, `pv_NN`, `cs_NN`, `fl_NNN`, `nw_NN` | Statements, Points of View, capital structure, filing extracts and news, by company |

## How debt is measured

Total debt is what the balance sheet calls borrowings: loans, notes, bonds, mortgages, credit lines and
commercial paper, current and long-term. Where a balance sheet shows them separately, it leaves out dealer
floor plans, rental fleets and the debt of a manufacturer's or dealer's finance arm; the amount left out is in
`debt_x`. Interest that is missing from the SEC data is estimated, and `int_note` says how.

## How red flags are checked

EDGAR's full-text search finds filings that contain words such as "forbearance agreement" or "substantial doubt".
Each filing is then opened, and the flag is kept only if the filing says it about the company itself: not about a
tenant or a customer, not as a standard contract clause, and not as something already resolved.

Some of the scripts that build the files are in `pipeline/`.

For information only. Not investment advice.
