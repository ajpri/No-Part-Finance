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


class SavingsGoalFixture:
    def setUp(self):
        initializeTestDatabase(self, "goals.db")
        self.cash = ledger.createAccount(self.connection, "Checking", "cash", openingBalance="100.00")
        self.otherCash = ledger.createAccount(self.connection, "Savings", "cash", openingBalance="15.00")

    def fixed(self, **changes):
        return dict(name="Phone", targetBasis="fixed", fixedTarget="100", accountId=self.cash, **changes)

    def summary(self):
        return ledger.savingsGoalsSummary(self.connection, today=date(2026, 12, 6))


class SavingsGoalAutomationTests(SavingsGoalFixture, unittest.TestCase):
    def testConfiguredAutomationUsesSignedBalanceChangesAndCapsAtTarget(self):
        expense = ledger.createCategory(self.connection, "Purchases")
        income = ledger.createCategory(self.connection, "Income", reportingRole="income")
        goalId = ledger.saveSavingsGoal(self.connection, {
            **self.fixed(saved="44", autoIncoming=True, coverShortfalls=True), "fixedTarget": "50"
        })
        with self.assertRaisesRegex(ledger.ValidationError, "already"):
            ledger.saveSavingsGoal(self.connection, self.fixed(autoIncoming=True) | {"name": "Other goal"})
        ledger.createTransfer(self.connection, "2026-12-06", self.otherCash, self.cash, "2")
        self.assertEqual(4600, ledger.readSavingsGoal(self.connection, goalId)["savedCents"])
        ledger.createTransaction(self.connection, self.cash, "2026-12-06", "Deposit", income, "10")
        self.assertEqual(5000, ledger.readSavingsGoal(self.connection, goalId)["savedCents"])
        purchase = ledger.createTransaction(self.connection, self.cash, "2026-12-06", "Purchase", expense, "77")
        self.assertEqual(3500, ledger.readSavingsGoal(self.connection, goalId)["savedCents"])
        ledger.updateTransaction(self.connection, purchase, self.cash, "2026-12-06", "Purchase", expense, "72")
        self.assertEqual(4000, ledger.readSavingsGoal(self.connection, goalId)["savedCents"])
        ledger.deleteTransaction(self.connection, purchase)
        self.assertEqual(5000, ledger.readSavingsGoal(self.connection, goalId)["savedCents"])
        ledger.reconcileAccountBalance(self.connection, self.cash, "45")
        self.assertEqual(5000, ledger.readSavingsGoal(self.connection, goalId)["savedCents"])
        ledger.createTransaction(self.connection, self.cash, "2026-12-06", "Refund", expense, "-3")
        self.assertEqual(5000, ledger.readSavingsGoal(self.connection, goalId)["savedCents"])
        ledger.createTransaction(self.connection, self.cash, "2026-12-06", "Large purchase", expense, "60")
        self.assertEqual(0, ledger.readSavingsGoal(self.connection, goalId)["savedCents"])
        self.assertEqual(-1200, self.summary()["accounts"][0]["balanceCents"])


class SimulatorGoalTests(SavingsGoalFixture, unittest.TestCase):
    def testSimulatorGoalAllocationUpgradesExistingSchema33Rows(self):
        from unittest.mock import patch

        path = self.databasePath.parent / "old-simulator.db"
        with patch.object(ledger, "addSimulatorGoalAllocation"):
            ledger.initializeDatabase(path)
        with closing(connectFixtureDatabase(path)) as old:
            ledger.createAccount(old, "Cash before upgrade", "cash")
            planId = ledger.createSimulatorPlan(old, "Existing plan", "2026-12-11")
            with old:
                rowId = old.execute("""INSERT INTO simulatorRows (planId, rowType, rowOrder, label, amountCents)
                    VALUES (?, 'spend', 1, 'Existing row', 600) RETURNING id""", (planId,)).fetchone()[0]
        ledger.initializeDatabase(path)
        with closing(connectFixtureDatabase(path)) as upgraded:
            row = upgraded.execute("SELECT * FROM simulatorRows WHERE id = ?", (rowId,)).fetchone()
            self.assertEqual((planId, "Existing row", 600, None, None), tuple(
                row[field] for field in ("planId", "label", "amountCents", "goalId", "executedAllocationCents")
            ))
            self.assertEqual(33, upgraded.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual([], upgraded.execute("PRAGMA foreign_key_check").fetchall())
        backup, = (path.parent / "backups").glob("pre-migration-v33-to-v33-*.db")
        with closing(sqlite3.connect(backup)) as original:
            self.assertEqual(("ok",), original.execute("PRAGMA integrity_check").fetchone())
            self.assertNotIn("goalId", {column[1] for column in original.execute("PRAGMA table_info(simulatorRows)")})

    def testSimulatorGoalProjectionUsesLiveEarmarksAndKeepsAccountBalances(self):
        goal = ledger.saveSavingsGoal(self.connection, self.fixed(saved="20", autoIncoming=True))
        outside = ledger.saveSavingsGoal(self.connection, {
            **self.fixed(saved="5"), "name": "Trips", "accountId": self.otherCash,
        })
        planId = ledger.createSimulatorPlan(self.connection, "Savings forecast", "2026-12-11")
        ledger.saveSimulatorRow(self.connection, planId, None, "live", self.cash)
        ledger.saveSimulatorRow(self.connection, planId, None, "income", toAccountId=self.cash, label="Expected check", amount="40")
        ledger.saveSimulatorRow(self.connection, planId, None, "transfer", self.cash, self.otherCash, label="Move savings", amount="20")
        ledger.saveSimulatorRow(self.connection, planId, None, "goalAllocation", goalId=goal, amount="110", label="Temporary note")
        outsideRow = ledger.saveSimulatorRow(self.connection, planId, None, "goalAllocation", goalId=outside, amount="-6")
        plan = ledger.simulatorWorkspace(self.connection, planId)["plan"]
        self.assertEqual(13000, plan["totals"]["savingsGoalsCents"])
        self.assertEqual(-1000, plan["totals"]["unallocatedMoneyCents"])
        checking, savings = plan["results"]
        self.assertEqual((12000, -1000), (checking["projectedBalanceCents"], checking["projectedUnassignedCents"]))
        self.assertEqual((3500, 3600), (savings["projectedBalanceCents"], savings["projectedUnassignedCents"]))
        self.assertTrue(checking["projectedGoals"][0]["outsideLimits"])
        self.assertTrue(savings["projectedGoals"][0]["outsideLimits"])
        self.assertEqual(-100, savings["projectedGoals"][0]["projectedSavedCents"])
        self.assertEqual("Phone", plan["rows"][3]["label"])
        ledger.deleteSavingsGoal(self.connection, outside, 1)
        plan = ledger.simulatorWorkspace(self.connection, planId)["plan"]
        row = next(row for row in plan["rows"] if row["id"] == outsideRow)
        self.assertTrue(row["goalUnavailable"])
        self.assertEqual(-600, row["amountCents"])
        self.assertEqual(-1000, plan["totals"]["unallocatedMoneyCents"])
        ledger.reconcileAccountBalance(self.connection, self.otherCash, "35")
        ledger.saveSavingsGoal(self.connection, {
            **self.fixed(saved="20", revision=1), "accountId": self.otherCash,
        }, goal)
        plan = ledger.simulatorWorkspace(self.connection, planId)["plan"]
        self.assertEqual(12000, plan["totals"]["unallocatedMoneyCents"])
        self.assertEqual(13000, plan["results"][1]["projectedGoals"][0]["projectedSavedCents"])

    def testSimulatorGoalExecutionUsesNetChangeAndPreservesGoalOnCleanup(self):
        goal = ledger.saveSavingsGoal(self.connection, self.fixed(saved="20"))
        planId = ledger.createSimulatorPlan(self.connection, "Execute allocations", "2026-12-11")
        ledger.saveSimulatorRow(self.connection, planId, None, "live", self.cash)
        rowId = ledger.saveSimulatorRow(self.connection, planId, None, "goalAllocation", goalId=goal, amount="100")
        rowPath = (planId, rowId)

        def apply(already, amount):
            return ledger.savingsGoalAllocation(self.connection, goal, {
                "alreadyAllocated": already, "allocate": amount, "revision": 1,
            }, save=True, simulatorRow=rowPath)

        with self.assertRaises(ledger.ValidationError):
            apply("20", "100")
        self.assertFalse(apply("20", "0")["executed"])
        self.assertEqual(0, self.connection.execute("SELECT executed FROM simulatorRows WHERE id = ?", (rowId,)).fetchone()[0])
        with self.connection:
            self.connection.execute("""CREATE TEMP TRIGGER failSimulatorGoalUpdate
                BEFORE UPDATE ON simulatorRows WHEN NEW.executed = 1
                BEGIN SELECT RAISE(ABORT, 'forced execution failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "forced execution failure"):
            apply("25", "55")
        self.assertEqual(2000, ledger.readSavingsGoal(self.connection, goal)["savedCents"])
        with self.connection:
            self.connection.execute("DROP TRIGGER failSimulatorGoalUpdate")
        self.assertTrue(apply("25", "55")["executed"])
        plan = ledger.simulatorWorkspace(self.connection, planId)["plan"]
        row = next(row for row in plan["rows"] if row["id"] == rowId)
        self.assertEqual((1, 6000, 10000), (row["executed"], row["effectiveAmountCents"], row["amountCents"]))
        self.assertIsNone(row["executedTransactionId"])
        self.assertEqual(2000, plan["totals"]["unallocatedMoneyCents"])
        self.assertEqual(0, self.connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
        ledger.deleteExecutedSimulatorRows(self.connection, planId, 1)
        self.assertEqual(8000, ledger.readSavingsGoal(self.connection, goal)["savedCents"])
        self.assertEqual(2000, ledger.simulatorWorkspace(self.connection, planId)["plan"]["totals"]["unallocatedMoneyCents"])


class SavingsGoalTests(SavingsGoalFixture, unittest.TestCase):
    def testTransferShortcutIsAtomicAndLeavesNoAssociation(self):
        fromGoal = ledger.saveSavingsGoal(self.connection, {
            **self.fixed(saved="80", coverShortfalls=True), "name": "Source"
        })
        toGoal = ledger.saveSavingsGoal(self.connection, {
            **self.fixed(saved="10"), "accountId": self.otherCash, "name": "Destination"
        })
        source = {"goalId": fromGoal, "goalRevision": 1}
        destination = {"goalId": toGoal, "goalRevision": 1}
        with self.assertRaisesRegex(ledger.ValidationError, "does not have that much saved"):
            ledger.createTransfer(self.connection, "2026-12-06", self.cash, self.otherCash, "90",
                fromGoalChoice=source, toGoalChoice=destination)
        self.assertEqual(0, self.connection.execute("SELECT count(*) FROM transactions").fetchone()[0])
        transferId = ledger.createTransfer(self.connection, "2026-12-06", self.cash, self.otherCash, "60",
            fromGoalChoice=source, toGoalChoice=destination)
        self.assertEqual([2000, 7000], [ledger.readSavingsGoal(self.connection, goal)["savedCents"] for goal in (fromGoal, toGoal)])
        transactionId = self.connection.execute("SELECT id FROM transactions WHERE transferId = ?", (transferId,)).fetchone()[0]
        ledger.deleteTransaction(self.connection, transactionId)
        self.assertEqual([2000, 7000], [ledger.readSavingsGoal(self.connection, goal)["savedCents"] for goal in (fromGoal, toGoal)])

    def testSharedCashShortfallRemovalMoveAndDelete(self):
        first = ledger.saveSavingsGoal(self.connection, self.fixed(saved="80"))
        second = ledger.saveSavingsGoal(self.connection, self.fixed(saved="20") | {"name": "Laptop"})
        with self.assertRaisesRegex(ledger.ValidationError, "unassigned"):
            ledger.saveSavingsGoal(self.connection, self.fixed(saved="0.01") | {"name": "Tablet"})
        with self.assertRaisesRegex(ledger.ValidationError, "unassigned"):
            ledger.saveSavingsGoal(self.connection, {**self.fixed(saved="20"), "name": "Laptop", "accountId": self.otherCash, "revision": 1}, second)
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
        ledger.saveSavingsGoal(self.connection, {**self.fixed(saved="15"), "name": "Laptop", "accountId": self.otherCash, "revision": 1}, second)
        self.assertEqual(2, self.summary()["count"])
        ledger.deleteSavingsGoal(self.connection, first, 2)
        ledger.updateAccount(self.connection, self.cash, "Checking", "cash", active=False)
        self.assertEqual(0, self.summary()["accounts"][0]["unassignedCents"])
        ledger.deleteSavingsGoal(self.connection, second, 2)
        self.assertEqual([], self.summary()["accounts"])
        self.assertEqual(0, self.connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0])
        events = self.connection.execute("SELECT action, beforeValues, afterValues FROM auditEvents WHERE recordType = 'savingsGoals' ORDER BY rowid").fetchall()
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
        def claim(name):
            with closing(connectFixtureDatabase(self.databasePath)) as connection:
                start.wait()
                try:
                    ledger.saveSavingsGoal(connection, self.fixed(saved="80") | {"name": name})
                except ledger.ValidationError as error:
                    return str(error)
                return "saved"
        with ThreadPoolExecutor(2) as workers:
            results = list(workers.map(claim, ("Phone", "Laptop")))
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
        ledger.initializeDatabase(self.databasePath)
        self.connection = connectFixtureDatabase(self.databasePath)
        self.assertEqual(33, self.connection.execute("PRAGMA user_version").fetchone()[0])
        self.assertEqual([], self.connection.execute("PRAGMA foreign_key_check").fetchall())
        backups = list((self.databasePath.parent / "backups").glob("pre-migration-v33-to-v33-*.db"))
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
        events = self.connection.execute("SELECT actorId, actorLabel FROM auditEvents WHERE recordType = 'savingsGoals' AND ledgerId = ? ORDER BY rowid DESC", (firstLedger,))
        self.assertEqual((str(otherOwner), "Other"), tuple(events.fetchone()))

    def testGoalSaveRequiresAUniqueNamePerAccount(self):
        createUser(self.connection, "owner", "Owner", "owner password", firstName="Owner")
        owner = createApp(self.databasePath).test_client()
        self.assertEqual(302, signIn(owner).status_code)
        endpoint = "/api/savings-goals"
        emergency = self.fixed() | {"name": "Emergency Fund"}
        checking = owner.post(endpoint, json=emergency)
        self.assertEqual(201, checking.status_code, checking.get_json())
        checkingId = checking.get_json()["id"]
        savings = owner.post(endpoint, json=emergency | {"accountId": self.otherCash})
        self.assertEqual(201, savings.status_code, savings.get_json())
        travel = owner.post(endpoint, json=emergency | {"name": "Travel"})
        self.assertEqual(201, travel.status_code, travel.get_json())
        travelId = travel.get_json()["id"]

        checkingUrl = f"{endpoint}/{checkingId}"
        edit = owner.put(checkingUrl, json=emergency | {"revision": 1})
        self.assertEqual(200, edit.status_code, edit.get_json())
        for response in (
            owner.post(endpoint, json=emergency | {"name": "  emergency fund  "}),
            owner.put(f"{endpoint}/{travelId}", json=emergency | {"revision": 1}),
            owner.put(checkingUrl, json=emergency | {"accountId": self.otherCash, "revision": 2}),
        ):
            self.assertEqual(400, response.status_code, response.get_json())
            self.assertEqual("name", response.get_json()["field"])
        self.assertEqual(self.cash, ledger.readSavingsGoal(self.connection, checkingId)["accountId"])
        self.assertEqual("Travel", ledger.readSavingsGoal(self.connection, travelId)["name"])
        self.assertEqual(3, self.summary()["count"])


class SavingsGoalFillTests(SavingsGoalFixture, unittest.TestCase):
    def testUnassignedGoalFillUsesDraftTargetAndSelectedAccount(self):
        goalId = ledger.saveSavingsGoal(self.connection, self.fixed(saved="40"))
        otherGoal = ledger.saveSavingsGoal(self.connection, self.fixed(saved="20") | {"name": "Laptop"})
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
            ledger.saveSavingsGoal(self.connection, self.fixed(saved="40") | {"name": "Tablet"})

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


class SavingsGoalBudgetTests(SavingsGoalFixture, unittest.TestCase):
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
        replacementId = ledger.createSinkingFundPlan(self.connection, policy, "yearly", "2026-12-06")
        self.assertNotEqual(sinkingId, replacementId)
        goal = self.summary()["goals"][0]
        self.assertIsNone(goal["targetCents"])
        self.assertEqual([{"key": f"removed:plan:{sinkingId}", "name": "Insurance"}], goal["missingBudgetItems"])
        self.assertEqual((3500, 3), (goal["savedCents"], goal["revision"]))
        event = self.connection.execute("SELECT afterValues FROM auditEvents WHERE recordType = 'savingsGoals' ORDER BY rowid DESC").fetchone()
        self.assertIn(f"removed:plan:{sinkingId}", json.loads(event[0])["selectedBudgetItems"])
        with self.assertRaisesRegex(ledger.SubmissionConflict, "Reload"):
            ledger.saveSavingsGoal(self.connection, self.fixed(saved="35") | {"revision": 3}, goalId)
        with self.assertRaisesRegex(ledger.ValidationError, "selected Budget item is unavailable"):
            ledger.saveSavingsGoal(self.connection, request | {"saved": "35", "revision": 3}, goalId)
        replacementKeys = [f"plan:{replacementId}" if key == f"plan:{sinkingId}" else key for key in keys]
        ledger.saveSavingsGoal(self.connection, request | {"selectedBudgetKeys": replacementKeys, "saved": "35", "revision": 3}, goalId)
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
        ledger.initializeDatabase(self.databasePath)
        self.connection = connectFixtureDatabase(self.databasePath)
        self.assertEqual(33, self.connection.execute("PRAGMA user_version").fetchone()[0])
        self.assertEqual([], self.connection.execute("PRAGMA foreign_key_check").fetchall())
        goals = self.summary()["goals"]
        self.assertEqual([(first, 10000, 3000, "all"), (second, 4000, 1500, "all")],
                         [(goal["id"], goal["targetCents"], goal["savedCents"], goal["budgetScope"]) for goal in goals])
        self.assertEqual(originalEventCount, self.connection.execute("SELECT COUNT(*) FROM auditEvents").fetchone()[0])
        backupPath, = (self.databasePath.parent / "backups").glob("pre-migration-v33-to-v33-*.db")
        with closing(sqlite3.connect(backupPath)) as backup:
            self.assertNotIn("selectedBudgetItems", [row[1] for row in backup.execute("PRAGMA table_info(savingsGoals)")])
            self.assertEqual([("ok",)], backup.execute("PRAGMA integrity_check").fetchall())
