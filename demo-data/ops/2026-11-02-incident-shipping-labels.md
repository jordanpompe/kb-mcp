---
title: "Incident review: shipping labels down on 1 November"
date: 2026-11-02
---
# Incident review: shipping labels down on 1 November

**Impact:** no online orders shipped from 08:10 to 15:40 on Saturday 1 November. 63 orders went out
one day late. 4 customers wrote in; nobody cancelled.

## What happened
The carrier switched to its new label API on 1 November as announced. Our shop plugin was still on
the old version. Sam had checked the plugin in October and saw an update was available, but
auto-updates are off on the shop and nobody installed it.

## How we fixed it
Lena installed the plugin update at 15:20 and re-printed the stuck labels. First new label at 15:40.

## What we change
1. A monthly "updates" slot on the first Monday: the shop, its plugins and the label printer driver.
2. Carrier announcements go to the shared ops inbox, not to Sam's personal inbox.
3. If labels fail for more than 30 minutes, we hand-write labels for the oldest orders using the
   carrier's web form (instructions are now in the handbook).

## Timeline
- 08:10 first failed label. 09:30 Lena tells Sam. 11:00 carrier support confirms the API change.
- 15:20 plugin updated. 15:40 labels print again. 18:00 the last late orders are packed.
