# Price Quote — Use Cases

> **Standards Version:** 2.2.0  
> **Document Status:** APPROVED  
> **Last Updated:** 2026-11-30  
> **Feature:** Price Quote

## Problem Statement and Objectives

Customers need a priced quote for a basket before they order, with large baskets discounted.

## Actors Registry

| Actor ID | Actor Name | Type | Status | Description |
|---|---|---|---|---|
| ACT-01 | Customer | USER | EXISTING | Asks for a quote for the items in a basket |

## Use Case Summary Matrix

| ID | Use Case | Primary Actor | Trigger | Category |
|---|---|---|---|---|
| UC-01 | Request a price quote | ACT-01 | Customer asks for a quote | Core |

## Detailed Use Cases

### UC-01: Request a price quote

- **Objective:** A customer gets the total price of a basket.
- **Trigger:** Customer asks for a quote.

| Flow ID | Type | Origin Step | Subject | Actor ID | Action | Result | Priority |
|---|---|---|---|---|---|---|---|
| SF-01.1 | SUCCESS | — | Customer asks for a quote | ACT-01 | Submit basket items with unit prices and quantities | Quote with the basket total is returned | HIGH |
| BE-01.1 | BOUNDARY | SF-01.1 | Basket is empty | ACT-01 | Submit an empty basket | The request is rejected and no quote is created | HIGH |
| BR-01.1 | BUSINESS_RULE | SF-01.1 | Total is over 1000 | ACT-01 | Submit a basket worth more than 1000 | A 5% discount is applied to the total | HIGH |

## Journey Map

| Use Case | Relation | Reference | Condition |
|---|---|---|---|
| UC-01 | STARTED_BY | ACT-01 | The customer has a basket to price |

## Assumptions and Constraints

- Prices are decimal amounts in one currency.

## Open Questions / Q&A Log

| # | Question | Asked In | Answer | Source | Impact |
|---|---|---|---|---|---|
| 1 | Where does the discount start? | Ideator | Strictly above 1000 | Product owner | Affects BR-01.1 |
