# AHledger API findings (forever.pvp.alliance.eu)
Inspected 2026-11-29 ~09:47–10:15 UTC via live requests.

## Access
- No key needed. Keyless: 300 req/min now, **30/min from 10 Dec 2026**; market-tool endpoints 60/min; price table 60 full downloads/hour/market from 10 Dec. A free key keeps 300/min and adds 30d history.
- 429/503 carry `Retry-After`. Honor `Cache-Control` (deals 10 min, signals/crafting/structure 15 min, prices/pricetable 1 min). Price table has ETag → 304 is free.
- Terms: free for personal use with credit "Prices from AHledger" linked. **From 10 Dec 2026: do not keep answers past their Cache-Control lifetime; archives need a commercial licence.** Decision: History stores only the scanner's own estimates and outcomes, not raw AHledger price archives.

## Freshness clocks
| Source | Timestamp seen |
|---|---|
| Market tools (`deals`, `signals`, `crafting`, `structure`) `pricesAsOf` | 07:15 UTC (2.5 h old) |
| `/health` lastFullScanAt for pvp/alliance/eu | 09:11 UTC |
| `/pricetable` header unix time | 09:11 UTC |
| `/prices/{item}` `latest.observedAt` | 09:47 UTC (may be partial scan) |
| `/tooltip` `observedAt` | 09:49 UTC |

Market tools lag the newest full scan by hours. Current buyouts come from the price table; market tools are only candidate generators / recipe definitions.

## Market age
Forever launched 5 Nov 2026; history starts 2026-11-05. All deals use `basis: "7d"`. Many prices are deflating post-launch (Thorium Bar median 18s vs 62s signal base), so historical medians overstate resale.

## Endpoints
- **deals**: top keys market, marketLabel, marketStatus, pricesAsOf, generatedAt, page, attribution, medianBasis, filters, notes, deals[]. Row: item{id,name,quality,url,chartUrl}, minBuyout, median (current scan), median30d, referenceMedian (7d), basis, discount, quantity, saving (≤20 units), salesPerDay, assessment, observedAt. `sort=sales` returns mostly cheap mass items (ammo); only 7/100 rows ≥ 5s.
- **signals**: totals{firingNow, fallingNow, scoredFirings, pricesFrom}, signals[]: item, fires, wins, hitRate, firingNow, fallingNow, tested, median, base, listed, perDay. **0 of 47 rows `tested`; hitRate all null**: no backtest evidence yet. Shown as trend info only.
- **crafting** (`all=1`): recipes[]: recipe{spellId,name,profession,skillRequired,acquisition}, result{id,name,quality,qtyMin,qtyMax,url,chartUrl}, resultPrice, netValue, cost, margin, marginRatio, resultSalesPerDay, resultListed, resultClearDays, profitPerDay, reagents[{id,name,qty,price}], unpriced[]. Blacksmithing: 484 recipes, 306 at ≤225. Mining: 18 recipes.
  - `resultPrice` and reagent `price` = scan **median**, not cheapest listing.
  - `acquisition` is unreliable: 479/484 say "trainer", including pattern drops. Known-recipe status comes from the user.
  - Some yields look wrong (Arcanite Skeleton Key qtyMin/Max = 2).
  - Forever adds recipes not in vanilla (Smelt Azerothium 235, Smelt Heavy Thorium 260, Molten Foundry 260, Obsidian-Infused Thorium 275).
- **pricetable**: plain text, rows separated by **newlines** (docs say colons). Header `AHL1|forever/pvp/alliance/eu|<unix>|<rows>`. Row `id:median:minBuyout:qty:median7d:median30d:low30d:high30d:salesPerDay×10`, empty = unknown. ~313 KB, 7,175 rows.
- **prices/{id}?range=7d**: latest{observedAt, source, minBuyout, median, quantity, auctions, median7d, median30d, median90d}, sales{estimatedPerDay, windowDays, coveredHours, method}, series[] hourly {t,min,median,p25,p75,quantity,auctions}.
- **items/{id}?game=forever**: id, name, quality, itemClass, itemSubclass, level, requiredLevel, **vendorSell** (copper), icon, url, chartUrl, attribution.
- **tooltip**: works only with the **dotted** market id (`/v1/tooltip/forever.pvp.alliance.eu?items=…`); the slashed form in the docs returns 404/400. Items: id, name, quality, icon, level, itemClass, median, minBuyout, quantity, observedAt, salesPerDay. No vendor price.
- **structure**: items[60]{item, depth, median, value, spread, turnover, supplyShock, volatility, samples}, supplyShocks[16], weekdays[7]{dow, priceIndex, listingIndex, days}.
- No endpoint gives order-book depth beyond min, median, p25/p75 and quantity, so the cost of buying N units past the cheapest is estimated.

## Worked example: why conservative resale matters
Smelt Azerothium (skill 235): API margin +34s (106 %) using median 69.41s. Current cheapest 34.00s, p25 35.55s, 7d median 51.34s. Undercutting the cheapest: ~0 % ROI → rejected (engine test reproduces this).

## AH cut and deposit (WoW Forever faction house)
- Cut 5 % of sale (game data per third-party guides; not published by Blizzard).
- Deposit = vendor sell price × 5 % / 20 % / 60 % for 2 / 8 / 24 h auctions, minimum **1c** since the 18 Nov EU maintenance (was 1s at launch). Refunded on sale, lost on expiry/cancel. The user agreed the basis is vendor price, not the buyout set; the basis remains a setting.
