# Damaged & Missing-in-Transit Policy
**Document ID:** `07_damaged_and_missing_items`
**Effective Date:** `2025-02-15`

## §1.1 Reporting Window
Claims for items arriving `damaged` or with a `missing_item` must be reported within **14 days** of the carrier delivery scan for Standard and Plus accounts, or within **30 days** of delivery for Enterprise accounts.

## §2.1 Photo Proof & Carrier Claim Threshold
Damaged-item claims with an order value exceeding **$100** require verified photo proof (`photo_proof_provided = true`) prior to automated refund execution so Ops can file a carrier damage claim. Claims at or below **$100** may be refunded without photo proof. Missing photo proof on claims over $100 requires human escalation.

## §3.1 Missing Item Partial Refund
When one or more units are missing from a multi-item shipment, issue a **partial refund** corresponding to the missing item(s)' value (plus proportional shipping if applicable) with **0% restocking fee**.
