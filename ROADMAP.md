# No Part Finance Roadmap

This file contains future product work. SPEC.md describes the implemented product.

Only Version Next is approved implementation scope. A request to develop Version Next authorizes its current milestones as one coordinated implementation batch; a request naming one milestone authorizes only that milestone. Plan at most one schema-version increment for the complete authorized batch. Version Soon, Version Later, and Deferred Ideas are not approved until explicitly promoted.



## Version Next

No items remain.

## Version Soon

### Save as Pending with savings goal selections

Let **Save as Pending** queue the usual Manual transaction, reimbursement, or transfer proposals, plus one separate Savings Goal proposal for each specific goal selected. Apply the same rule to the purchase and reimbursement and to both sides of a transfer. An outflow proposes a release for that entry's amount, and an inflow proposes an allocation. If two selections use the same goal, create two separate goal proposals.

Keep every proposal independent, with no links between them. Editing one row leaves the other rows as entered. Use the existing Pending checkboxes to approve or reject each proposal on its own or approve selected proposals together. Let the reviewer edit a goal adjustment in Pending. Queue the goal proposal even if it exceeds the current goal limit, then enforce saved-amount, target, and cash availability limits at approval.

**Automatic** continues to run at approval and creates no separate goal proposal. When the reviewer selects a financial proposal and a goal adjustment for the same account together, apply the adjustment to the designated goal using the existing approval rule for explicit adjustments on that account.

### Simulator reimbursement

When recording a planned Simulator row with **Also log reimbursement** checked, regular **Save** records the main transaction and reimbursement together in one database transaction. Mark the Simulator row Executed only after both entries are saved.

### Edit Account reconciliation warning

Keep **Reconcile Balance** separate. When **Save** would discard an entered actual balance, warn the user before closing. Let them return to the form or confirm that they want to discard that value and save the account settings.

### Budget inline template changes

In the Monthly Recurring, Sinking Funds, and Expected Monthly Income forms, ask for confirmation when switching templates would discard unsaved inline template edits. **Cancel** keeps the current selection and edits. **Discard edits and switch** loads the new template and preserves the rest of the Budget form. Switch immediately when the template has no unsaved edits.

### Open decisions

- Decide how an explicit **Unassigned** choice affects **Save as Pending** when the account has automatic allocation enabled.
- Review the current behavior for entries sent to Pending from Simulator. The Simulator row stays Planned after approval.

## Version Later

These ideas preserve product direction but are not approved implementation scope. Promote and fully design one before implementation.

No items remain.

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
