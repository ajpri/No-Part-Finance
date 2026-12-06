# No Part Finance Roadmap

This file contains future product work. SPEC.md describes the implemented product.

Only Version Next is approved implementation scope. A request to develop Version Next authorizes its current milestones as one coordinated implementation batch; a request naming one milestone authorizes only that milestone. Plan at most one schema-version increment for the complete authorized batch. Version Soon, Version Later, and Deferred Ideas are not approved until explicitly promoted.



## Version Next

### Update Savings Goals through the integrations API

Add Bearer-authenticated updates for existing Savings Goals. Define the write authorization and editable fields, including whether the endpoint can change earmarked amounts, before implementation. Use the current goal revision, enforce ledger isolation and existing goal and allocation validation, and record the change atomically in the audit log. Verify that stale and foreign goal IDs cannot change a goal and that authorized updates preserve the transaction history and account balances.

## Version Soon

No items remain.

## Version Later

These ideas preserve product direction but are not approved implementation scope. Promote and fully design one before implementation.


## Deferred Ideas

The following are not current implementation requirements unless deliberately promoted into a future release:

```text
Additional expense analysis
Additional reporting periods
Net worth
Bank integrations
Recurring transaction automation
Other financial tools
```

Do not build scaffolding for deferred features unless a committed release actually requires it.
