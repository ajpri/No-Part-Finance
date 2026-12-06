"""Financial, persistence, and authorization checks for Savings Goals."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
import json
import sqlite3
from threading import Barrier
import unittest

import tests  # Enable the guard before importing application modules.
from app import createApp
import database as ledger
from tests.test_support import connectFixtureDatabase, initializeTestDatabase, signIn
from users import createUser


class SavingsGoalTests(unittest.TestCase):
    def setUp(self):
        initializeTestDatabase(self, "goals.db")
        self.cash = ledger.createAccount(self.connection, "Checking", "cash", openingBalance="100.00")
        self.otherCash = ledger.createAccount(self.connection, "Savings", "cash", openingBalance="15.00")

    def fixed(self, **changes):
        return dict(name="Phone", targetBasis="fixed", fixedTarget="100", accountId=self.cash, **changes)

    def summary(self):
        return ledger.savingsGoalsSummary(self.connection, today=date(2026, 12, 6))

    def testSharedCashShortfallRemovalMoveAndDelete(self):
        first = ledger.saveSavingsGoal(self.connection, self.fixed(saved="80"))
        second = ledger.saveSavingsGoal(self.connection, self.fixed(saved="20"))
        with self.assertRaisesRegex(ledger.ValidationError, "unassigned"):
            ledger.saveSavingsGoal(self.connection, self.fixed(saved="0.01"))
        with self.assertRaisesRegex(ledger.ValidationError, "unassigned"):
            ledger.saveSavingsGoal(self.connection, {**self.fixed(saved="20"), "accountId": self.otherCash, "revision": 1}, second)
        with self.assertRaisesRegex(ledger.ValidationError, "savings goals first"):
            ledger.updateAccount(self.connection, self.cash, "Checking", "cash", active=False)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.connection:
                self.connection.execute("DELETE FROM accounts WHERE id = ?", (self.cash,))
        balances = ledger.accountBalances(self.connection, accountIds=[self.cash, self.otherCash])
        self.assertEqual({"Checking": 10000, "Savings": 1500}, {row["name"]: row["balanceCents"] for row in balances})
        ledger.reconcileAccountBalance(self.connection, self.cash, "0")
        self.assertEqual(-10000, self.summary()["accounts"][0]["unassignedCents"])
        ledger.savingsGoalAllocation(self.connection, first, {"alreadyAllocated": "80", "allocate": "-5", "revision": 1}, save=True)
        self.assertEqual(-9500, self.summary()["accounts"][0]["unassignedCents"])
        ledger.saveSavingsGoal(self.connection, {**self.fixed(saved="15"), "accountId": self.otherCash, "revision": 1}, second)
        self.assertEqual(2, self.summary()["count"])
        ledger.deleteSavingsGoal(self.connection, first, 2)
        ledger.updateAccount(self.connection, self.cash, "Checking", "cash", active=False)
        self.assertEqual(0, self.summary()["accounts"][0]["unassignedCents"])
        ledger.deleteSavingsGoal(self.connection, second, 2)
        self.assertEqual([], self.summary()["accounts"])
        self.assertEqual(0, self.connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
        events = self.connection.execute("SELECT action, beforeValues, afterValues FROM auditEvents WHERE recordType = 'savingsGoals' ORDER BY id").fetchall()
        self.assertEqual(["insert", "insert", "update", "update", "delete", "delete"], [event["action"] for event in events])
        self.assertEqual("Checking", json.loads(events[0]["afterValues"])["accountName"])
        self.assertEqual(7500, json.loads(events[4]["beforeValues"])["savedCents"])

    def testLiveBudgetOverrideRoundingFundedAndUnavailable(self):
        expense = ledger.createCategory(self.connection, "Flexible expense")
        flex = ledger.createFlexibleCategoryBudget(self.connection, expense, "31.51")
        income = ledger.createCategory(self.connection, "Reimbursement", reportingRole="income")
        template = ledger.createTemplate(self.connection, "Expected reimbursement", None, "Test", income, "1.50")
        ledger.createExpectedIncomePlan(self.connection, template, "2026-12-06")
        request = {"name": "Buffer", "accountId": self.cash, "targetBasis": "budget", "budgetMonths": 3,
                   "rounding": "5.00", "ignoreExpectedIncome": True, "saved": "82", "targetDate": ""}
        goalId = ledger.saveSavingsGoal(self.connection, request)
        goal = self.summary()["goals"][0]
        self.assertEqual((3151, 9453, 9500, None), tuple(goal[key] for key in (
            "monthlyBaseCents", "unroundedTargetCents", "targetCents", "paceCents")))
        request["ignoreExpectedIncome"] = False
        ledger.saveSavingsGoal(self.connection, {**request, "revision": 1}, goalId)
        self.assertEqual(9500, self.summary()["goals"][0]["targetCents"])
        ledger.updateFlexibleCategoryBudget(self.connection, flex, expense, "24.01")
        goal = self.summary()["goals"][0]
        self.assertEqual((7000, 8200, 1200, True), tuple(goal[key] for key in (
            "targetCents", "savedCents", "aboveTargetCents", "completed")))
        ledger.savingsGoalAllocation(self.connection, goalId, {"alreadyAllocated": "82", "allocate": "-2", "revision": 2}, save=True)
        ledger.updateFlexibleCategoryBudget(self.connection, flex, expense, "1.00")
        goal = self.summary()["goals"][0]
        self.assertIsNone(goal["targetCents"])
        self.assertIsNone(self.summary()["remainingCents"])
        self.assertEqual(8000, goal["savedCents"])
        with self.assertRaisesRegex(ledger.ValidationError, "current target"):
            ledger.savingsGoalAllocation(self.connection, goalId, {"alreadyAllocated": "81", "revision": 3}, save=True)

    def testPaceIncludesTodayAndClampsShortMonths(self):
        for today, due, expected in (
            (date(2026, 12, 6), "2027-02-16", (3, 10001, False)),
            (date(2024, 1, 31), "2024-02-29", (2, 15001, False)),
            (date(2026, 12, 6), "2026-12-06", (1, 30001, False)),
            (date(2026, 12, 6), "2026-12-05", (None, None, True)),
            (date(2026, 12, 6), None, (None, None, False)),
        ):
            with self.subTest(today=today, due=due):
                pace = ledger.savingsGoalProgress({"targetDate": due, "savedCents": 0}, 30001, today)
                self.assertEqual(expected, tuple(pace[key] for key in ("contributions", "paceCents", "pastDue")))

    def testAtomicAuditFailureAndCompetingAllocations(self):
        start = Barrier(2)
        def claim():
            with closing(connectFixtureDatabase(self.databasePath)) as connection:
                start.wait()
                try:
                    ledger.saveSavingsGoal(connection, self.fixed(saved="80"))
                except ledger.ValidationError as error:
                    return str(error)
                return "saved"
        with ThreadPoolExecutor(2) as workers:
            results = list(workers.map(lambda _: claim(), range(2)))
        self.assertCountEqual(["saved", "The account does not have enough unassigned money."], results)
        goal = self.summary()["goals"][0]
        with self.connection:
            self.connection.execute("""CREATE TRIGGER failGoalAudit BEFORE INSERT ON auditEvents
                WHEN NEW.recordType = 'savingsGoals' BEGIN SELECT RAISE(ABORT, 'Test audit failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "Test audit failure"):
            ledger.savingsGoalAllocation(self.connection, goal["id"], {"alreadyAllocated": "70", "revision": 1}, save=True)
        self.assertEqual((8000, 1), tuple(self.connection.execute("SELECT savedCents, revision FROM savingsGoals").fetchone()))

    def testUnpublishedVersionUpgradeAndExport(self):
        createUser(self.connection, "owner", "Owner", "owner password", firstName="Owner")
        with self.connection:
            for row in self.connection.execute("SELECT name FROM sqlite_master WHERE name LIKE 'savingsGoalBudgetDeleted%'").fetchall():
                self.connection.execute(f'DROP TRIGGER "{row["name"]}"')
            self.connection.execute("DROP TRIGGER savingsGoalsAccountActive")
            self.connection.execute("DROP TABLE savingsGoals")
            self.connection.execute("PRAGMA user_version = 33")
        self.connection.close()
        ledger.initializeDatabase(self.databasePath, allowUnpublishedVersion33=True)
        self.connection = connectFixtureDatabase(self.databasePath)
        self.assertEqual(32, self.connection.execute("PRAGMA user_version").fetchone()[0])
        self.assertEqual([], self.connection.execute("PRAGMA foreign_key_check").fetchall())
        backups = list((self.databasePath.parent / "backups").glob("pre-migration-v33-to-v32-*.db"))
        self.assertEqual(1, len(backups))
        with closing(sqlite3.connect(backups[0])) as backup:
            self.assertIsNone(backup.execute("SELECT 1 FROM sqlite_master WHERE name = 'savingsGoals'").fetchone())
            self.assertEqual((10000,), backup.execute("SELECT balanceOffsetCents FROM accounts WHERE id = ?", (self.cash,)).fetchone())
        goalId = ledger.saveSavingsGoal(self.connection, self.fixed(saved="10"))
        exported = self.databasePath.with_name("export.db")
        ledger.exportLedgerDatabase(self.connection, exported)
        with closing(sqlite3.connect(exported)) as connection:
            self.assertEqual((goalId, self.cash, 1000), connection.execute("SELECT id, accountId, savedCents FROM savingsGoals").fetchone())
            self.assertEqual([], connection.execute("PRAGMA foreign_key_check").fetchall())

    def testBrowserAuthorizationValidationAndStaleWrites(self):
        createUser(self.connection, "owner", "Owner", "owner password", firstName="Owner")
        createUser(self.connection, "auditor", "Auditor", "auditor password", firstName="Auditor")
        app = createApp(self.databasePath)
        owner, auditor = app.test_client(), app.test_client()
        self.assertEqual(302, signIn(owner).status_code)
        self.assertEqual(302, signIn(auditor, "Auditor", "auditor password").status_code)
        endpoint = "/api/savings-goals"
        self.assertEqual(403, auditor.post(endpoint, json=self.fixed()).status_code)
        self.assertEqual(403, owner.post(endpoint, headers={"X-CSRF-Token": "invalid"}, json=self.fixed()).status_code)
        for changes in ({"name": "Bad\nname"}, {"fixedTarget": "0"}, {"accountId": "invalid"},
                        {"saved": "-1"}, {"targetDate": "2026-02-29"}, {"saved": "100.01"}):
            with self.subTest(changes=changes):
                self.assertEqual(400, owner.post(endpoint, json={**self.fixed(), **changes}).status_code)
        response = owner.post(endpoint, json=self.fixed(saved="10"))
        self.assertEqual(201, response.status_code, response.get_json())
        goalId = response.get_json()["id"]
        self.assertEqual(goalId, auditor.get("/api/budget?includeSavingsGoals=true").get_json()["savingsGoals"]["goals"][0]["id"])
        self.assertEqual(1, auditor.get("/api/dashboard?includeSavingsGoals=true").get_json()["savingsGoals"]["count"])
        self.assertNotIn("savingsGoals", auditor.get("/api/dashboard").get_json())
        self.assertNotIn("savingsGoals", auditor.get("/api/budget").get_json())
        payload = {"alreadyAllocated": "10", "allocate": "5", "revision": 1}
        self.assertEqual(200, owner.put(f"{endpoint}/{goalId}/allocation", json=payload).status_code)
        self.assertEqual(409, owner.put(f"{endpoint}/{goalId}/allocation", json=payload).status_code)
        self.assertEqual(409, owner.delete(f"{endpoint}/{goalId}", json={"revision": 1}).status_code)
        self.assertEqual(200, owner.delete(f"{endpoint}/{goalId}", json={"revision": 2}).status_code)

    def testSelectedLedgerIsolationAndMemberEditing(self):
        from users import createOwner
        ownerId = createUser(self.connection, "owner", "Owner", "owner password", firstName="Owner")
        firstLedger = self.connection.ledgerId
        firstGoal = ledger.saveSavingsGoal(self.connection, self.fixed(saved="10"))
        otherOwner = createOwner(self.connection, "Other", "other password", firstName="Other")
        otherLedger = self.connection.execute("SELECT ledgerId FROM ledgerAccess WHERE userId = ?", (otherOwner,)).fetchone()[0]
        ledger.bindLedger(self.connection, firstLedger, "user", ownerId, "Owner")
        invitation = ledger.sendSharingInvitation(self.connection, "Other", "member")
        ledger.decideSharingInvitation(self.connection, invitation, otherOwner, "accept")
        ledger.bindLedger(self.connection, otherLedger, "user", otherOwner, "Other")
        otherCash = ledger.createAccount(self.connection, "Other Cash", "cash", openingBalance="100.00")
        otherGoal = ledger.saveSavingsGoal(self.connection, {**self.fixed(), "accountId": otherCash})
        with self.assertRaisesRegex(ledger.ValidationError, "unavailable"):
            ledger.deleteSavingsGoal(self.connection, firstGoal, 1)
        with self.assertRaisesRegex(ledger.ValidationError, "unavailable"):
            ledger.saveSavingsGoal(self.connection, self.fixed())
        app = createApp(self.databasePath)
        member = app.test_client()
        self.assertEqual(302, signIn(member, "Other", "other password").status_code)
        firstHeaders = {"X-Ledger-ID": firstLedger}
        otherHeaders = {"X-Ledger-ID": otherLedger}
        self.assertEqual([firstGoal], [goal["id"] for goal in member.get("/api/budget?includeSavingsGoals=true", headers=firstHeaders).get_json()["savingsGoals"]["goals"]])
        self.assertEqual([otherGoal], [goal["id"] for goal in member.get("/api/budget?includeSavingsGoals=true", headers=otherHeaders).get_json()["savingsGoals"]["goals"]])
        edited = member.put(f"/api/savings-goals/{firstGoal}/allocation", headers=firstHeaders,
                            json={"alreadyAllocated": "10", "allocate": "5", "revision": 1})
        self.assertEqual(200, edited.status_code, edited.get_json())
        events = self.connection.execute("SELECT actorId, actorLabel FROM auditEvents WHERE recordType = 'savingsGoals' AND ledgerId = ? ORDER BY id DESC", (firstLedger,))
        self.assertEqual((str(otherOwner), "Other"), tuple(events.fetchone()))

    def testUnassignedGoalFillUsesDraftTargetAndSelectedAccount(self):
        goalId = ledger.saveSavingsGoal(self.connection, self.fixed(saved="40"))
        otherGoal = ledger.saveSavingsGoal(self.connection, self.fixed(saved="20"))
        before = list(self.connection.iterdump())
        cases = (
            (self.fixed(saved="5"), 4000),
            (self.fixed(saved="5") | {"fixedTarget": "30"}, 3000),
            (self.fixed(saved="40") | {"goalId": goalId, "revision": 1}, 8000),
            (self.fixed(saved="0") | {"accountId": self.otherCash, "goalId": goalId, "revision": 1}, 1500),
            (self.fixed(saved="50"), None),
            (self.fixed(saved="."), None),
            (self.fixed(saved="5") | {"accountId": ""}, None),
        )
        for payload, suggestedCents in cases:
            with self.subTest(payload=payload):
                result = ledger.savingsGoalTargetPreview(self.connection, payload)
                if suggestedCents is None:
                    self.assertNotIn("unassignedHelper", result)
                else:
                    self.assertEqual({"amountCents": suggestedCents, "inputValue": ledger.moneyInputValue(suggestedCents)},
                                     result["unassignedHelper"])
        self.assertEqual(before, list(self.connection.iterdump()))
        ledger.savingsGoalAllocation(self.connection, otherGoal, {"alreadyAllocated": "20", "allocate": "30", "revision": 1}, save=True)
        with self.assertRaisesRegex(ledger.ValidationError, "unassigned"):
            ledger.saveSavingsGoal(self.connection, self.fixed(saved="40"))

    def testUnassignedAllocationFillKeepsAlreadyAllocatedDraftAndRespectsTarget(self):
        goalId = ledger.saveSavingsGoal(self.connection, self.fixed(saved="40") | {"fixedTarget": "55"})
        before = list(self.connection.iterdump())
        for alreadyAllocated, allocate, expected in (
            ("40", "", {"amountCents": 1500, "inputValue": "15.00"}),
            ("45", "3", {"amountCents": 1000, "inputValue": "10.00"}),
            ("45", "10", None),
            ("60", "-15", None),
        ):
            with self.subTest(alreadyAllocated=alreadyAllocated, allocate=allocate):
                result = ledger.savingsGoalAllocation(self.connection, goalId,
                    {"revision": 1, "alreadyAllocated": alreadyAllocated, "allocate": allocate})
                self.assertEqual(expected, result.get("unassignedHelper"))
        self.assertEqual(before, list(self.connection.iterdump()))
        ledger.reconcileAccountBalance(self.connection, self.cash, "30")
        result = ledger.savingsGoalAllocation(self.connection, goalId,
            {"revision": 1, "alreadyAllocated": "40", "allocate": "-5"})
        self.assertNotIn("unassignedHelper", result)
        self.assertNotIn("validationMessage", result)

    def testSelectedBudgetItemsFollowMonthlyAmountsAndCannotRebindDeletedRows(self):
        expense = ledger.createCategory(self.connection, "Bills")
        income = ledger.createCategory(self.connection, "Reimbursements", reportingRole="income")
        rent = ledger.createTemplate(self.connection, "Rent", self.cash, "Housing", expense, "40.25")
        policy = ledger.createTemplate(self.connection, "Insurance", self.otherCash, "Policy", expense, "30.01")
        refund = ledger.createTemplate(self.connection, "Expected refund", self.cash, "Reimbursement", income, "5.00")
        ledger.setPaychecksPerYear(self.connection, "26")
        monthlyId = ledger.createSinkingFundPlan(self.connection, rent, "monthly", "2026-12-06")
        sinkingId = ledger.createSinkingFundPlan(self.connection, policy, "quarterly", "2026-12-06")
        flexibleId = ledger.createFlexibleCategoryBudget(self.connection, expense, "12.34")
        incomeId = ledger.createExpectedIncomePlan(self.connection, refund, "2026-12-06")
        credit = ledger.createAccount(self.connection, "Example card", "credit", "Credit Card")
        paymentId = ledger.createPlannedCreditPayment(self.connection, "2026-12-06", credit, "Debt", "20")
        keys = [f"plan:{monthlyId}", f"flexible:{flexibleId}", f"plan:{sinkingId}", f"payment:{paymentId}", f"income:{incomeId}"]
        request = {
            "name": "Selected reserve", "accountId": self.cash, "targetBasis": "budget",
            "budgetScope": "selected", "selectedBudgetKeys": keys, "budgetMonths": 3,
            "rounding": "10", "ignoreExpectedIncome": True, "saved": "40",
        }
        preview = ledger.savingsGoalTargetPreview(self.connection, request)
        self.assertEqual((7760, 23280, 24000), tuple(preview[key] for key in (
            "monthlyBaseCents", "unroundedTargetCents", "targetCents")))
        goalId = ledger.saveSavingsGoal(self.connection, request)
        catalog = ledger.savingsGoalsSummary(self.connection, includeBudgetItems=True)["budgetItems"]
        self.assertEqual([4025, 1234, 1001, 2000, -500], [item["monthlyCents"] for item in catalog])
        self.assertEqual([self.cash, None, self.otherCash, credit, self.cash], [item["accountId"] for item in catalog])
        self.assertEqual(["Monthly", "Flexible", "Sinking fund", "Debt payment", "Expected income"],
                         [item["type"] for item in catalog])
        self.assertFalse(self.summary()["goals"][0]["ignoreExpectedIncome"])
        ledger.updateFlexibleCategoryBudget(self.connection, flexibleId, expense, "18.34")
        self.assertEqual(26000, self.summary()["goals"][0]["targetCents"])
        ledger.updateFlexibleCategoryBudget(self.connection, flexibleId, expense, "18.34", active=False)
        goal = self.summary()["goals"][0]
        self.assertIsNone(goal["targetCents"])
        self.assertEqual([{"key": f"flexible:{flexibleId}", "name": "Bills"}], goal["missingBudgetItems"])
        self.assertEqual(4000, goal["savedCents"])
        with self.assertRaisesRegex(ledger.ValidationError, "current target"):
            ledger.savingsGoalAllocation(self.connection, goalId, {"alreadyAllocated": "40", "allocate": "1", "revision": 1}, save=True)
        ledger.savingsGoalAllocation(self.connection, goalId, {"alreadyAllocated": "40", "allocate": "-5", "revision": 1}, save=True)
        ledger.updateFlexibleCategoryBudget(self.connection, flexibleId, expense, "18.34")
        self.assertEqual(26000, self.summary()["goals"][0]["targetCents"])
        ledger.deleteSinkingFundPlan(self.connection, sinkingId)
        self.assertEqual(sinkingId, ledger.createSinkingFundPlan(self.connection, policy, "yearly", "2026-12-06"))
        goal = self.summary()["goals"][0]
        self.assertIsNone(goal["targetCents"])
        self.assertEqual([{"key": f"removed:plan:{sinkingId}", "name": "Insurance"}], goal["missingBudgetItems"])
        self.assertEqual((3500, 3), (goal["savedCents"], goal["revision"]))
        event = self.connection.execute("SELECT afterValues FROM auditEvents WHERE recordType = 'savingsGoals' ORDER BY id DESC").fetchone()
        self.assertIn(f"removed:plan:{sinkingId}", json.loads(event[0])["selectedBudgetItems"])
        with self.assertRaisesRegex(ledger.SubmissionConflict, "Reload"):
            ledger.saveSavingsGoal(self.connection, self.fixed(saved="35") | {"revision": 3}, goalId)
        ledger.saveSavingsGoal(self.connection, request | {"saved": "35", "revision": 3}, goalId)
        self.assertEqual(23000, self.summary()["goals"][0]["targetCents"])

    def testSelectedBudgetItemsRejectInvalidOrNonpositiveSelections(self):
        category = ledger.createCategory(self.connection, "Income", reportingRole="income")
        template = ledger.createTemplate(self.connection, "Reimbursement", None, "Test", category, "10")
        incomeId = ledger.createExpectedIncomePlan(self.connection, template, "2026-12-06")
        request = {"name": "Reserve", "accountId": self.cash, "targetBasis": "budget",
                   "budgetScope": "selected", "budgetMonths": 3}
        for keys in ([], [f"income:{incomeId}", f"income:{incomeId}"], ["plan:9876"], [5]):
            with self.subTest(keys=keys), self.assertRaises(ledger.ValidationError):
                ledger.savingsGoalTargetPreview(self.connection, request | {"selectedBudgetKeys": keys})
        with self.assertRaisesRegex(ledger.ValidationError, "positive target"):
            ledger.saveSavingsGoal(self.connection, request | {"selectedBudgetKeys": [f"income:{incomeId}"]})
        self.assertEqual(0, self.summary()["count"])

    def testSelectedBudgetUpgradePreservesEarlierVersion33Goals(self):
        expense = ledger.createCategory(self.connection, "Bills")
        ledger.createFlexibleCategoryBudget(self.connection, expense, "20")
        first = ledger.saveSavingsGoal(self.connection, self.fixed(saved="30"))
        second = ledger.saveSavingsGoal(self.connection, {
            "name": "Reserve", "accountId": self.cash, "targetBasis": "budget",
            "budgetMonths": 2, "saved": "15", "rounding": "5",
        })
        with self.connection:
            for row in self.connection.execute("""SELECT name FROM sqlite_master WHERE name LIKE 'savingsGoalBudgetDeleted%'
                OR name IN ('auditsavingsGoalsINSERT', 'auditsavingsGoalsUPDATE', 'auditsavingsGoalsDELETE')""").fetchall():
                self.connection.execute(f'DROP TRIGGER "{row["name"]}"')
            self.connection.execute("ALTER TABLE savingsGoals DROP COLUMN selectedBudgetItems")
            ledger.installTableAuditTriggers(self.connection, ("savingsGoals",))
            self.connection.execute("PRAGMA user_version = 33")
        originalEventCount = self.connection.execute("SELECT COUNT(*) FROM auditEvents").fetchone()[0]
        self.connection.close()
        ledger.initializeDatabase(self.databasePath, allowUnpublishedVersion33=True)
        self.connection = connectFixtureDatabase(self.databasePath)
        self.assertEqual(32, self.connection.execute("PRAGMA user_version").fetchone()[0])
        self.assertEqual([], self.connection.execute("PRAGMA foreign_key_check").fetchall())
        goals = self.summary()["goals"]
        self.assertEqual([(first, 10000, 3000, "all"), (second, 4000, 1500, "all")],
                         [(goal["id"], goal["targetCents"], goal["savedCents"], goal["budgetScope"]) for goal in goals])
        self.assertEqual(originalEventCount, self.connection.execute("SELECT COUNT(*) FROM auditEvents").fetchone()[0])
        backupPath, = (self.databasePath.parent / "backups").glob("pre-migration-v33-to-v32-*.db")
        with closing(sqlite3.connect(backupPath)) as backup:
            self.assertNotIn("selectedBudgetItems", [row[1] for row in backup.execute("PRAGMA table_info(savingsGoals)")])
            self.assertEqual([("ok",)], backup.execute("PRAGMA integrity_check").fetchall())
