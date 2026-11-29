# WoW Forever AH Opportunity Scanner

Personal research tool for the **WoW: Forever EU PvP Alliance** Auction House
(`forever.pvp.alliance.eu`). It reads public market data from the
[AHledger API](https://ahledger.com/developers) and recommends a small number of
liquid, profitable trades:

1. **Flips**: buy listings below a conservative resale price, relist them.
2. **Smelting**: buy ore, smelt (Mining ≤ 275, Dark Iron excluded), sell bars.
3. **Blacksmithing**: buy reagents, craft (skill ≤ 225), sell the result.

It **never** buys, bids, cancels or lists anything, never touches the game client
or game files, and never asks for account details. Prices from AHledger.

## Install
1. On GitHub open **Actions → Test and build Windows installer**, click the newest
   green run and download the **WoW-AH-Scanner-Setup** artifact, or download the
   Setup `.exe` from the newest entry under **Releases**.
2. Unzip if needed and run `WoW-AH-Scanner-Setup-x.y.z.exe`. No admin rights or
   Python needed. Tick "Create a desktop shortcut".
3. Start **WoW AH Scanner** from the desktop or Start menu.

**Updates are automatic** (from version 1.2.0): the app checks GitHub every
hour, downloads a new version, verifies it against GitHub's published SHA-256
digest, installs it silently and restarts itself. A running scan is allowed to
finish first. Settings and history are kept. Turn it off under Settings →
Scanning → *Install updates automatically*.

**Your data** lives in `%LOCALAPPDATA%\WoW_AH_Scanner` (settings, history,
logs, item cache), separate from the program, so installs and updates never
replace it. Uninstalling leaves it in place; delete the folder to remove it.

* **Kept indefinitely:** every scan, every opportunity found (with the price seen
  after its selling time), disappeared opportunities, and a permanent archive of
  your own Auctionator data: the daily low/high price and quantity of every item
  and every auction you posted. Auctionator itself forgets old days; the archive
  doesn't (about 150 MB a year).
* **Safe across versions:** the history database is upgraded in place by additive
  migrations (never dropping data), settings files from older or newer versions
  load with your values kept, and before every automatic update a copy of the
  database and settings is saved in `data\backups` (last 10 kept). Every build
  tests a silent update over data left by an older version.
* Raw AHledger price tables are not archived: their terms (from 10 Dec 2026)
  allow keeping their data only for its cache lifetime.

## Using it
* The app scans once at start and then every 60 minutes while it is open
  (untick *Scan automatically* to scan only with **Scan now**). Closing the
  window stops scanning. A "Downloading market data" label shows whenever it
  is contacting AHledger.
* **Opportunities**: click a row for the full calculation, price chart,
  reagents, risks and a link to the item on AHledger. For flips, buy at most
  the recommended quantity and never above **Max buy**.
* **Recipes**: tick the recipes you have actually learned.
* **Market trends**: AHledger signals. They have no tested track record on this
  new market yet, so they are information, not recommendations.
* **History**: past scans, every opportunity found with the price observed after
  its expected selling time, and opportunities that disappeared.
* **Your Auctionator scans**: the app reads Auctionator's saved data from your
  WoW Forever folder (found automatically, or set it in Settings). Where your
  own scan is newer than AHledger's, your cheapest prices and quantities are
  used, and results are recalculated within 10 seconds of WoW saving the file
  (on `/reload`, logout or exit). Its vendor prices fill gaps in deposit data,
  and your posting history appears under History → My postings. The file is
  only read, never changed.
* **Settings**: bankroll, limits, skills, AH rules, scan interval. A free
  AHledger API key (ahledger.com account page) makes scans faster after
  10 Dec 2026, when keyless access drops to 30 requests/minute.

## How the calculations work

All money is integer **copper** (10,000c = 1g). Every number shown is marked as
*guaranteed* (follows from AH rules and listed prices) or an *estimate*.

### Market data and freshness
* Current prices come from the AHledger **price table** (refreshed after each
  full scan). The `deals` and `crafting` endpoints run hours behind, so they
  are only used to pick items to examine and to read recipe definitions.
* Data older than **3 hours** (setting) is stale: nothing is recommended.
* Missing data → the opportunity is rejected, never filled in.

### Conservative resale price (per unit)
```
reference = lowest of: 7-day median, 24 h median of hourly 25th percentiles,
            current median, and (for crafted/smelted output only) the current
            cheapest listing
price     = reference − 1 % undercut
if the 7-day trend is falling:
price     = price × (1 + trend_per_day × expected_hold_days), floor 50 % of reference
```
Rejected when there's no 7-day median, fewer than 3 hourly points in 24 h, or the
75th percentile is more than 50 % above the 25th (erratic market).

For a flip, the cheapest listing is excluded from the reference because it is the
one you buy.

### Liquidity and holding period
```
units_we_sell_per_hour = market sales/day × 25 % capture ÷ 24
expected_hold_hours    = units ÷ units_we_sell_per_hour
```
Rejected above 72 h (setting). Flips need ≥ 5 sales/day, crafted output ≥ 1/day.

### Auction House costs (WoW Forever faction house)
* **Cut**: 5 % of the sale price, rounded up. Paid only when the item sells.
* **Deposit**: vendor sell price × 5 % (2 h) / 20 % (8 h) / 60 % (24 h), minimum
  1c per auction. Refunded on sale, lost on expiry/cancel. Rates and the basis
  (vendor price or listing price) are settings.
* **Expected deposit loss**: list all units; after each round of length D,
  `max(0, units − rate × D × k)` are unsold and lose their deposit. The
  duration with the lowest expected loss is chosen. The first deposit is
  counted as cash needed up front, not as a cost.

### Profit and ROI
```
net revenue = resale × units − AH cut − expected deposit loss
net profit  = net revenue − acquisition cost
net ROI     = net profit ÷ acquisition cost
```
* Flip acquisition cost = cheapest listing × quantity. The app also shows a
  **maximum buy price** (the price at which ROI is exactly 15 %). Only the
  cheapest listing is visible in the data, so stop buying above that price.
* Crafting/smelting cost = Σ reagent qty × **current median** price (buying many
  units walks past the cheapest listing). Output uses the recipe's **minimum**
  yield.

### Filters and sizing (defaults, all editable)
| Rule | Default |
|---|---|
| Minimum net ROI | 15 % (preferred 25 %) |
| Flip sales/day | ≥ 5 |
| Max units bought | 20 % of visible supply (10 listed → 2) |
| Max cash per item (cost + up-front deposit) | 20g |
| Cash reserve | 20g of the 100g bankroll → 80g investable |
| Blacksmithing / Mining | ≤ 225 / ≤ 275, Dark Iron always excluded |

For each candidate the quantity with the highest expected net profit that passes
every rule is chosen. Candidates are then funded in order of net profit, ROI and
liquidity until the 80g is used; a candidate that doesn't fit is shrunk to the
largest quantity that still passes, or skipped.

### Risk
Medium/High risk comes from: hold > 24 h (> 48 h counts twice), price falling > 2 %/day,
25th–75th percentile spread > 25 %, ROI below 25 %. Recipes not marked as
known are flagged.

## Development
```
pip install -r requirements-dev.txt
python -m pytest                 # unit, service and offscreen UI tests
python app/main.py               # run from source (data goes to ./data and ./config)
python tools/live_check.py       # one real scan, text report
pyinstaller packaging/scanner.spec --noconfirm   # Windows build
```
Every push to `main` runs the tests on Windows, a live scan report
(`live-report` artifact), builds the app and the installer. Publishing a GitHub
release (tag `vX.Y.Z`) builds that version and attaches the Setup `.exe` to it.

Layout: `app/models` (money, settings, data), `app/services` (API client,
parsers, scanner, history), `app/engine` (fees, pricing, sizing),
`app/strategies` (flip, smelting/crafting), `app/ui` (PySide6), `tests/`,
`packaging/` (PyInstaller, Inno Setup).
API investigation notes: [`docs/api_findings.md`](docs/api_findings.md).
