# Price Quote — Technical Design Document

> **Standards Version:** 2.3.0  
> **Document Status:** APPROVED  
> **Last Updated:** 2026-11-30  
> **Feature:** Price Quote  
> **Owner:** Dridh pilot corpus  
> **Source Use Case Document:** `001-USE-CASES.md`  
> **Source Revision:** pilot-corpus-v1

## Document Control

This document is the approved design baseline of the Dridh qualification pilot corpus.

## Blocking Reviewers

N/A — no blocking reviewers are registered for the pilot corpus.

## Problem Statement & Resources

Customers need a priced quote for a basket; baskets above 1000 get a 5% discount.

## Definitions

Basket item: a name, a unit price and a quantity. Quote: the basket total after any discount.

## Scope

Pricing a basket for UC-01, including the empty-basket boundary and the discount rule.

## Out of Scope

Taxes, currencies and persistence.

## Target Dates and Milestones

N/A — the pilot runs in one sitting.

## Design Summary

A pure Python module computes the quote; it has no I/O.

## Design Details

### System Context and Architecture

The quote service is a new in-process component called by its tests.

### Component Responsibilities

### CMP-01: Quote Service

- Status: new.
- Responsibility: validates a basket and computes its total, applying the discount rule.
- Flow IDs: SF-01.1, BE-01.1, BR-01.1.

### Internal and External Data Flow

The caller passes basket items; the service returns the total or raises an error for an empty basket.

### Use Case-to-Design Traceability Matrix

| UC ID | Flow IDs | Catering Component(s) | API / Event | Design Decision (DD-N) |
|---|---|---|---|---|
| UC-01 | SF-01.1, BE-01.1, BR-01.1 | CMP-01 — Quote Service | quote_total(items) | DD-1 |

### Data Ownership and Persistence

Nothing is stored; the quote is computed on each call.

### Scalability and Future Evolution

A single call prices one basket; no scaling concern.

## Design Decisions

#### DD-1: Use Decimal arithmetic

- **Context / Problem:** Prices must not suffer binary floating-point rounding.
- **Decision:** Compute with decimal.Decimal and round the total to two places.
- **Alternatives Considered:** Floats; integer cents.
- **Rationale:** Decimal is exact for the given prices and readable.
- **Consequences / Trade-offs:** Callers pass prices as strings or Decimals.
- **Affected Components:** CMP-01 — Quote Service.
- **Related Use Cases / Flows:** UC-01, SF-01.1, BR-01.1.
- **Reversibility:** Reversible.
- **Evidence / References:** N/A.

## Dependencies

None beyond the Python standard library.

## API Design

### API Inventory

quote_total(items).

### OpenAPI Specification

N/A — the quote service is an in-process Python function.

## Events

### Event Inventory

N/A — no events.

### AsyncAPI Specification

N/A — no events.

## Data Model

Basket items are passed in; nothing is persisted.

| Record | Field | Type | Notes |
|---|---|---|---|
| BasketItem | name | string | Item name |
| BasketItem | unit_price | decimal | Price of one unit |
| BasketItem | quantity | integer | At least 1 |

## Quality Approach

### Quality Risks and Assumptions

Rounding and the exact discount threshold are the main risks; see R1.

### Test Scope

SF-01.1, BE-01.1 and BR-01.1.

### Test Strategy

Unit tests with the standard library test runner.

### Environments and Test Data

A Python container with no external services.

### Route to Release

Release once the tests pass.

## Well-Architected Considerations

### Cost Considerations

None.

### Security & Privacy Considerations

No personal or payment data is handled.

## Expected Level of Effort

One component, a few small stories.

## Open Questions And Assumptions

The discount starts strictly above 1000.

## OPTIONAL — Technical Overview Supporting Sections

N/A — the optional sections below are kept for reviewers.

## Technical Justifications / Alternative Designs

N/A — see DD-1.

## Integration/Migration Plan

N/A — new module.

## Rollback Plan

N/A — remove the module.

## Feature Flags

N/A — no feature flag.

## Feature/Service Logic

An empty basket raises ValueError; otherwise the total is the sum of unit price times quantity, less 5% above 1000.

## Scaling Estimate

N/A — in-process arithmetic.

## Monitoring & Alerting

N/A — no runtime service.

## Failure Scenarios And Recovery

Invalid input raises ValueError; nothing needs recovery.

## Risks

### Automation Risk Controls

| Flag | Value | Rationale |
|---|---|---|
| security_sensitive | NO | The quote module is in-process arithmetic with no such concern. |
| changes_authentication | NO | The quote module is in-process arithmetic with no such concern. |
| changes_authorization | NO | The quote module is in-process arithmetic with no such concern. |
| handles_personal_data | NO | The quote module is in-process arithmetic with no such concern. |
| handles_financial_or_regulated_data | NO | The quote module is in-process arithmetic with no such concern. |
| changes_public_api | NO | The quote module is in-process arithmetic with no such concern. |
| changes_event_contract | NO | The quote module is in-process arithmetic with no such concern. |
| changes_database_schema | NO | The quote module is in-process arithmetic with no such concern. |
| requires_data_migration | NO | The quote module is in-process arithmetic with no such concern. |
| destructive_migration | NO | The quote module is in-process arithmetic with no such concern. |
| changes_encryption_or_key_handling | NO | The quote module is in-process arithmetic with no such concern. |
| changes_infrastructure_or_iam | NO | The quote module is in-process arithmetic with no such concern. |
| changes_secrets_or_credentials | NO | The quote module is in-process arithmetic with no such concern. |
| one_way_door | NO | The quote module is in-process arithmetic with no such concern. |
| changes_operational_recovery_or_backup | NO | The quote module is in-process arithmetic with no such concern. |

### R1: Rounding at the discount threshold

A total of exactly 1000 must not be discounted; tests cover the boundary.

## Acceptance Criteria

The quote matches the stated rules for normal, empty and large baskets.

## AI Systems

N/A — this feature does not introduce an AI system.

## TDD Completion Checklist

- [x] Use cases traced in Table 13.

## Document References

- `001-USE-CASES.md`
