"""Malformed edit IDs must fail validation without changing financial state."""

import tempfile
import unittest
from pathlib import Path

import tests  # Enable the database guard before importing application modules.
from app import createApp
import database as ledger
from tests.test_support import ownerClient
from tests.test_support import connectFixtureDatabase as connectDatabase


class AccountIdValidationTests(unittest.TestCase):
    def setUp(self):
        self.temporaryDirectory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporaryDirectory.cleanup)
        self.databasePath = Path(self.temporaryDirectory.name) / "validation.db"
        self.application = createApp(self.databasePath)
        self.application.config["TESTING"] = True
        self.client = ownerClient(self.application)
        self.connection = connectDatabase(self.databasePath)
        self.addCleanup(self.connection.close)
        self.cashId = ledger.createAccount(self.connection, "Cash", "cash", openingBalance="100.00")
        self.creditId = ledger.createAccount(self.connection, "Credit", "credit", openingBalance="20.00")
        self.categoryId = ledger.createCategory(self.connection, "Expense")
        self.transactionId = ledger.createTransaction(self.connection, self.cashId, "2026-10-01", "Purchase", self.categoryId, "1.00")
        self.transferId = ledger.createTransfer(self.connection, "2026-10-01", self.cashId, self.creditId, "2.00")
        self.planId = ledger.createSimulatorPlan(self.connection, "Plan", "2026-10-01")
        self.rowId = ledger.saveSimulatorRow(self.connection, self.planId, None, "transfer", self.cashId, self.creditId, label="Payment", amount="3.00")

    def testSimulatorTemplateSelectionAndBufferDefault(self):
        template = ledger.createTemplate(self.connection, "Spend template", self.cashId,
                                         "Planned groceries", self.categoryId, "12.00")
        rowsPath = f"/api/simulator/plans/{self.planId}/rows"
        spend = {"rowType": "spend", "fromAccountId": self.cashId, "categoryId": self.categoryId,
                 "label": "Planned groceries", "amount": "12.00", "selectedTemplateId": template}
        saved = self.client.post(rowsPath, json=spend)
        self.assertEqual(201, saved.status_code)
        spendId = saved.get_json()["id"]
        def readRow(rowId):
            plan = self.client.get(f"/api/simulator?plan={self.planId}").get_json()["plan"]
            return next(row for row in plan["rows"] if row["id"] == rowId)

        self.assertEqual(template, readRow(spendId)["selectedTemplateId"])
        ledger.updateTemplate(self.connection, template, "Renamed template", self.cashId,
                              "New default", self.categoryId, "13.00")
        self.assertEqual((template, "Planned groceries", 1200),
                         tuple(readRow(spendId)[field] for field in ("selectedTemplateId", "label", "amountCents")))
        self.assertEqual(200, self.client.patch(f"{rowsPath}/{spendId}", json={
            **spend, "label": "Changed groceries", "selectedTemplateId": None,
        }).status_code)
        self.assertEqual((None, self.categoryId), tuple(readRow(spendId)[field] for field in ("selectedTemplateId", "categoryId")))

        recreated = self.client.post(rowsPath, json=spend)
        self.assertEqual(201, recreated.status_code)
        ledger.deleteTemplate(self.connection, template)
        deletedTemplateRow = readRow(recreated.get_json()["id"])
        self.assertIsNone(deletedTemplateRow["selectedTemplateId"])
        self.assertEqual("Planned groceries", deletedTemplateRow["label"])

        buffer = {"rowType": "buffer", "fromAccountId": self.cashId, "amount": "4.00"}
        saved = self.client.post(rowsPath, json=buffer)
        self.assertEqual(201, saved.status_code)
        bufferId = saved.get_json()["id"]
        self.assertEqual("Buffer", readRow(bufferId)["label"])
        self.assertEqual(200, self.client.patch(f"{rowsPath}/{bufferId}", json={**buffer, "label": "Custom buffer"}).status_code)
        self.assertEqual("Custom buffer", readRow(bufferId)["label"])

    def testSchema33AddsSimulatorTemplateSelectionWithVerifiedBackup(self):
        import sqlite3
        from contextlib import closing

        with self.connection:
            self.connection.execute("ALTER TABLE simulatorRows DROP COLUMN selectedTemplateId")
        before = dict(self.connection.execute("SELECT * FROM simulatorRows WHERE id = ?", (self.rowId,)).fetchone())
        ledger.initializeDatabase(self.databasePath)
        upgraded = dict(self.connection.execute("SELECT * FROM simulatorRows WHERE id = ?", (self.rowId,)).fetchone())
        self.assertEqual({**before, "selectedTemplateId": None}, upgraded)
        self.assertEqual(33, self.connection.execute("PRAGMA user_version").fetchone()[0])
        self.assertEqual([], self.connection.execute("PRAGMA foreign_key_check").fetchall())
        ledger.initializeDatabase(self.databasePath)
        backupPath, = (self.databasePath.parent / "backups").glob("pre-migration-v33-to-v33-*.db")
        with closing(sqlite3.connect(backupPath)) as backup:
            self.assertEqual((33,), backup.execute("PRAGMA user_version").fetchone())
            self.assertEqual(("ok",), backup.execute("PRAGMA integrity_check").fetchone())
            self.assertNotIn("selectedTemplateId", [column[1] for column in backup.execute("PRAGMA table_info(simulatorRows)")])

    def financialSnapshot(self):
        return {
            table: [tuple(row) for row in self.connection.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in ("accounts", "transactions", "simulatorRows")
        }

    def operations(self):
        return (
            ("transaction", "accountId", self.cashId),
            ("transfer", "fromAccountId", self.cashId),
            ("transfer", "toAccountId", self.creditId),
            ("simulator", "fromAccountId", self.cashId),
            ("simulator", "toAccountId", self.creditId),
        )

    def requestDetails(self, operation):
        payload = {"date": "2026-10-02", "description": "Edited", "amount": "4.00"}
        if operation == "transaction":
            payload.update(accountId=self.cashId, categoryId=self.categoryId)
            return "PATCH", f"/api/transactions/{self.transactionId}", payload
        payload.update(fromAccountId=self.cashId, toAccountId=self.creditId)
        if operation == "transfer":
            return "PATCH", f"/api/transfers/{self.transferId}", payload
        return "POST", f"/api/simulator/plans/{self.planId}/rows/{self.rowId}/transfer", payload

    def callBackend(self, operation, payload):
        if operation == "transaction":
            return ledger.updateTransaction(self.connection, self.transactionId, payload.get("accountId"), payload["date"], payload["description"], self.categoryId, payload["amount"])
        arguments = (payload["date"], payload.get("fromAccountId"), payload.get("toAccountId"), payload["amount"], payload["description"])
        if operation == "transfer":
            return ledger.updateTransfer(self.connection, self.transferId, *arguments)
        return ledger.recordSimulatorTransfer(self.connection, self.planId, self.rowId, *arguments)

    def testMalformedIdsRaiseValidationAndPreserveFinancialState(self):
        before = self.financialSnapshot()
        for operation, field, _ in self.operations():
            for invalidId in (None, "", "bad-id", [], {}):
                with self.subTest(operation=operation, field=field, invalidId=invalidId):
                    _, _, payload = self.requestDetails(operation)
                    payload[field] = invalidId
                    with self.assertRaises(ledger.ValidationError):
                        self.callBackend(operation, payload)
                    self.assertEqual(before, self.financialSnapshot())

    def testMalformedAndMissingIdsReturn400WithoutWrites(self):
        before = self.financialSnapshot()
        for operation, field, _ in self.operations():
            for invalidId in (None, "", "bad-id", [], {}, "missing"):
                with self.subTest(operation=operation, field=field, invalidId=invalidId):
                    method, path, payload = self.requestDetails(operation)
                    if invalidId == "missing":
                        del payload[field]
                    else:
                        payload[field] = invalidId
                    response = self.client.open(path, method=method, json=payload)
                    self.assertEqual(400, response.status_code)
                    self.assertIsInstance(response.get_json()["error"], str)
                    self.assertEqual(before, self.financialSnapshot())

    def testMalformedSelectorAndSortFieldsFailWithoutFinancialOrAuditWrites(self):
        from unittest.mock import patch
        templateId = ledger.createTemplate(self.connection, "Expense preset", self.cashId, "Purchase", self.categoryId, "4.00")
        incomeId = ledger.createCategory(self.connection, "Income", reportingRole="income")
        incomeTemplateId = ledger.createTemplate(self.connection, "Income preset", self.cashId, "Income", incomeId, "5.00")
        expectedId = ledger.createExpectedIncomePlan(self.connection, incomeTemplateId, "2026-10-02")
        sinkingId = ledger.createSinkingFundPlan(self.connection, templateId, "monthly", "2026-10-02")
        paymentAccountId = ledger.createAccount(self.connection, "Payment Card", "credit", "Credit Card")
        paymentId = ledger.createPlannedCreditPayment(self.connection, "2026-10-02", paymentAccountId, "Payment", "5.00")
        transaction = {"date": "2026-10-02", "accountId": self.cashId, "categoryId": self.categoryId, "description": "Purchase", "amount": "4.00"}
        transfer = {"date": "2026-10-02", "fromAccountId": self.cashId, "toAccountId": self.creditId, "description": "Payment", "amount": "4.00"}
        template = {"name": "Expense preset", "accountId": self.cashId, "description": "Purchase", "categoryId": self.categoryId, "amount": "4.00"}
        cases = [
            ("POST", "/api/transactions", transaction, ("accountId", "categoryId")),
            ("PATCH", f"/api/transactions/{self.transactionId}", transaction, ("accountId", "categoryId")),
            ("POST", "/api/transfers", transfer, ("fromAccountId", "toAccountId")),
            ("PATCH", f"/api/transfers/{self.transferId}", transfer, ("fromAccountId", "toAccountId")),
            ("POST", "/api/templates", {**template, "name": "New preset"}, ("accountId", "categoryId")),
            ("PATCH", f"/api/templates/{templateId}", template, ("accountId", "categoryId")),
            ("POST", "/api/categories", {"name": "New category"}, ("parentCategoryId", "displayOrder")),
            ("PATCH", f"/api/categories/{self.categoryId}", {"name": "Expense"}, ("parentCategoryId", "displayOrder")),
            ("POST", "/api/accounts", {"name": "New account", "accountClass": "cash"}, ("displayOrder",)),
            ("POST", "/api/expected-income-plans", {"expectedDate": "2026-10-02"}, ("templateId",)),
            ("POST", "/api/sinking-funds", {"frequency": "monthly", "expectedDate": "2026-10-02"}, ("templateId",)),
            ("POST", "/api/flexible-budgets", {"monthlyTarget": "5.00"}, ("categoryId",)),
            ("POST", "/api/planned-credit-payments", {"expectedDate": "2026-10-02", "description": "Payment", "amount": "5.00"}, ("accountId",)),
            ("POST", f"/api/simulator/plans/{self.planId}/rows", {"rowType": "spend", "fromAccountId": self.cashId, "label": "Spend", "amount": "4.00"}, ("fromAccountId", "categoryId")),
            ("PATCH", f"/api/expected-income-plans/{expectedId}", {"expectedDate": "2026-10-02", "active": False}, ("templateId",)),
            ("PATCH", f"/api/sinking-funds/{sinkingId}", {"frequency": "monthly", "expectedDate": "2026-10-02", "active": False}, ("templateId",)),
            ("PATCH", f"/api/planned-credit-payments/{paymentId}", {"expectedDate": "2026-10-02", "description": "Payment", "amount": "5.00", "active": False}, ("accountId",)),
        ]
        before = list(self.connection.iterdump())
        invalidValues = ([], {}, True, False, 1.5, "bad-id", "1_0", "1.0", "\u0661", 2 ** 63, -(2 ** 63) - 1)
        with patch.object(self.application.logger, "exception") as unexpectedFailure:
            for method, path, payload, fields in cases:
                for field in fields:
                    for value in invalidValues + ((None,) if field == "displayOrder" else ()):
                        with self.subTest(method=method, path=path, field=field, value=value):
                            response = self.client.open(path, method=method, json={**payload, field: value})
                            self.assertEqual(400, response.status_code, response.get_data(as_text=True))
                            self.assertTrue(response.get_json()["error"])
            unexpectedFailure.assert_not_called()
        for value in invalidValues:
            for operation in (
                lambda: ledger.createTransaction(self.connection, value, "2026-10-02", "Purchase", self.categoryId, "1.00"),
                lambda: ledger.createTransaction(self.connection, self.cashId, "2026-10-02", "Purchase", value, "1.00"),
                lambda: ledger.createCategory(self.connection, "Invalid parent", parentCategoryId=value),
            ):
                with self.assertRaises(ledger.ValidationError):
                    operation()
        self.assertEqual(before, list(self.connection.iterdump()))

    def testIntegerStringSelectorsSortOrdersAndOptionalReferencesRemainSupported(self):
        parentId = ledger.createCategory(self.connection, "Empty parent")
        category = self.client.post("/api/categories", json={"name": "Child", "parentCategoryId": str(parentId), "displayOrder": "-20"})
        self.assertEqual(201, category.status_code)
        childId = category.get_json()["id"]
        preset = self.client.post("/api/templates", json={"name": "Typed preset", "accountId": str(self.cashId), "categoryId": str(childId), "description": "Purchase", "amount": "1.23"})
        self.assertEqual(201, preset.status_code)
        transaction = self.client.post("/api/transactions", json={"accountId": str(self.cashId), "categoryId": str(childId), "date": "2026-10-02", "description": "Purchase", "amount": "1.23"})
        self.assertEqual(201, transaction.status_code)
        self.assertEqual((parentId, -20), tuple(self.connection.execute("SELECT parentCategoryId,displayOrder FROM categories WHERE id=?", (childId,)).fetchone()))
        self.assertEqual((self.cashId, childId), tuple(self.connection.execute("SELECT accountId,categoryId FROM transactionTemplates WHERE id=?", (preset.get_json()["id"],)).fetchone()))
        self.assertEqual((self.cashId, childId, -123), tuple(self.connection.execute("SELECT accountId,categoryId,amountCents FROM transactions WHERE id=?", (transaction.get_json()["id"],)).fetchone()))
        for index, empty in enumerate((None, "")):
            partial = self.client.post("/api/templates", json={"name": f"Partial {index}", "accountId": empty, "categoryId": empty})
            standalone = self.client.post("/api/categories", json={"name": f"Standalone {index}", "parentCategoryId": empty})
            self.assertEqual(201, partial.status_code)
            self.assertEqual(201, standalone.status_code)
        self.assertEqual([], self.connection.execute("PRAGMA foreign_key_check").fetchall())

    def testIntegerStringIdsStillSucceed(self):
        for operation in ("transaction", "transfer", "simulator"):
            with self.subTest(operation=operation):
                method, path, payload = self.requestDetails(operation)
                for field in ("accountId", "fromAccountId", "toAccountId"):
                    if field in payload:
                        payload[field] = str(payload[field])
                response = self.client.open(path, method=method, json=payload)
                self.assertEqual(201 if operation == "simulator" else 200, response.status_code)
        self.assertEqual([], self.connection.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual("ok", self.connection.execute("PRAGMA integrity_check").fetchone()[0])


class BrowserRecordIdTests(unittest.TestCase):
    setUp = AccountIdValidationTests.setUp
    financialSnapshot = AccountIdValidationTests.financialSnapshot
    browserHeaders = {"X-Browser-Record-Ids": "uuid"}

    def browser(self, method, path, payload=None, ledgerId=None):
        headers = dict(self.browserHeaders)
        if ledgerId:
            headers["X-Ledger-ID"] = ledgerId
        response = self.client.open(path, method=method, json=payload, headers=headers)
        self.assertLess(response.status_code, 400, response.get_json())
        return response.get_json()

    def testBrowserUuidFlowsThroughTransactionsGoalsAndBudget(self):
        from uuid import UUID

        accounts = self.browser("GET", "/api/accounts")
        cash = next(account["id"] for account in accounts if account["name"] == "Cash")
        self.assertEqual(4, UUID(cash).version)
        category = self.browser("GET", "/api/categories")[0]["id"]
        self.assertEqual((self.categoryId, 4), (category, UUID(category).version))
        transaction = next(event for event in self.browser("GET", f"/api/transactions?period=all&accountId={cash}")
                           if event["description"] == "Purchase")
        self.assertEqual((cash, category), (transaction["accountId"], transaction["categoryId"]))
        edit = {"accountId": cash, "categoryId": category, "date": "2026-10-03", "description": "Edited", "amount": "4.00"}
        self.browser("PATCH", f"/api/transactions/{transaction['id']}", edit)
        self.assertEqual(-400, self.connection.execute("SELECT amountCents FROM transactions WHERE id = ?", (self.transactionId,)).fetchone()[0])

        template = self.browser("POST", "/api/templates", {**edit, "name":"Browser template"})["id"]
        plan = self.browser("POST", "/api/sinking-funds", {
            "templateId": template, "expectedDate": "2026-10-03", "frequency": "monthly"
        })["id"]
        key = f"plan:{plan}"
        goal = self.browser("POST", "/api/savings-goals", {
            "name": "Reserve", "accountId": cash, "targetBasis": "budget", "budgetMonths": 2,
            "budgetScope": "selected", "selectedBudgetKeys": [key],
        })["id"]
        self.assertEqual(4, UUID(goal).version)
        self.assertEqual(goal, self.connection.execute("SELECT id FROM savingsGoals").fetchone()[0])
        summary = self.browser("GET", "/api/budget?includeSavingsGoals=true")["savingsGoals"]
        self.assertEqual((goal, cash, [key], 800), tuple(summary["goals"][0][field] for field in
            ("id", "accountId", "selectedBudgetKeys", "targetCents")))
        self.assertEqual([key], [item["key"] for item in summary["budgetItems"]])
        self.assertEqual(self.cashId, cash)
        # Simulator plan URLs and nested account references use the same UUIDs.
        simulator = self.browser("GET", "/api/simulator")["plan"]
        self.assertEqual(cash, simulator["rows"][0]["fromAccountId"])
        self.assertEqual(simulator["id"], simulator["rows"][0]["planId"])
        self.assertEqual(simulator, self.browser("GET", f"/api/simulator?plan={simulator['id']}")["plan"])

    def testExistingSchema33GetsStableUuidsAndPreservesItsBackup(self):
        import sqlite3
        from contextlib import closing

        before = self.financialSnapshot()
        with self.connection:
            triggers = self.connection.execute("SELECT name FROM sqlite_schema WHERE type = 'trigger' AND name GLOB 'browserId*'").fetchall()
            for trigger in triggers:
                self.connection.execute(f'DROP TRIGGER "{trigger["name"]}"')
            self.connection.execute("DROP TABLE browserRecordIds")

        ledger.initializeDatabase(self.databasePath)
        self.assertEqual(before, self.financialSnapshot())
        self.assertEqual(33, self.connection.execute("PRAGMA user_version").fetchone()[0])
        beforeRestart = self.browser("GET", "/api/accounts")
        ledger.initializeDatabase(self.databasePath)
        self.assertEqual(beforeRestart, self.browser("GET", "/api/accounts"))
        backupPath, = (self.databasePath.parent / "backups").glob("pre-migration-v33-to-v33-*.db")
        with closing(sqlite3.connect(backupPath)) as backup:
            self.assertEqual((33,), backup.execute("PRAGMA user_version").fetchone())
            self.assertIsNone(backup.execute("SELECT 1 FROM sqlite_schema WHERE name = 'browserRecordIds'").fetchone())
        destination = self.databasePath.with_name("portable.db")
        ledger.exportLedgerDatabase(self.connection, destination)
        with closing(connectDatabase(destination)) as exported:
            self.assertEqual({row["id"] for row in beforeRestart}, {row[0] for row in exported.execute("SELECT id FROM accounts")})

    def testUuidKeysMigrateFromExistingSchema33WithPendingAndPlanningLinks(self):
        from contextlib import closing
        from unittest.mock import patch
        from users import createUser

        path = self.databasePath.with_name("legacy-accounts.db")
        with patch.object(ledger, "migrateUuidKeys"):
            ledger.initializeDatabase(path)
        with closing(connectDatabase(path)) as connection:
            createUser(connection, "owner", "Legacy Owner", "old fixture password", firstName="Legacy")
            cash = ledger.createAccount(connection, "Legacy cash", "cash", openingBalance="100")
            parent = ledger.createCategory(connection, "Legacy rollup")
            category = ledger.createCategory(connection, "Legacy expense", parent)
            income = ledger.createCategory(connection, "Legacy income", reportingRole="income")
            with connection:
                connection.execute("INSERT INTO applicationSettings (key, value) VALUES ('reimbursementCategoryId', ?)", (str(income),))
            transaction = ledger.createTransaction(connection, cash, "2026-10-01", "Purchase", category, "10")
            template = ledger.createTemplate(connection, "Legacy template", cash, "Purchase", category, "15")
            goal = ledger.saveSavingsGoal(connection, {
                "name": "Legacy goal", "accountId": cash, "targetBasis": "fixed", "fixedTarget": "40", "saved": "10"
            })
            integration = ledger.createIntegrationSecret(connection, "Legacy integration")
            content = {"submissionId": "caller-chosen", "accountId": cash, "categoryId": category,
                       "date": "2026-10-01", "description": "Proposed purchase", "amount": "2"}
            pending, _ = ledger.submitPendingEntry(connection, integration, content)
            proposedGoal = {"submissionId": "goal-adjustment", "type": "goal", "goalId": goal, "goalRevision": 1, "amount": "-2"}
            goalPending, _ = ledger.submitPendingEntry(connection, integration, proposedGoal)
            expected = {(kind, key): value for kind, key, value in connection.execute(
                "SELECT recordType, recordId, publicId FROM browserRecordIds WHERE active = 1"
            )}
            ledgerId = connection.ledgerId

        ledger.initializeDatabase(path)
        with closing(connectDatabase(path)) as connection:
            cashUuid = expected["accounts", cash]
            categoryUuid = expected["categories", category]
            parentUuid = expected["categories", parent]
            incomeUuid = expected["categories", income]
            goalUuid = expected["savingsGoals", goal]
            self.assertEqual(33, connection.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual(cashUuid, connection.execute("SELECT id FROM accounts WHERE name='Legacy cash'").fetchone()[0])
            self.assertEqual(parentUuid, connection.execute("SELECT parentCategoryId FROM categories WHERE id = ?", (categoryUuid,)).fetchone()[0])
            self.assertEqual(incomeUuid, connection.execute("SELECT value FROM applicationSettings WHERE key = 'reimbursementCategoryId'").fetchone()[0])
            for table, record in (("transactions", transaction), ("transactionTemplates", template)):
                self.assertEqual((cashUuid, categoryUuid), tuple(connection.execute(
                    f"SELECT accountId, categoryId FROM {table} WHERE id = ?", (expected[table, record],)
                ).fetchone()))
            self.assertEqual(cashUuid, ledger.readSavingsGoal(connection, goalUuid)["accountId"])
            self.assertEqual(9000, ledger.accountBalances(connection, accountIds=[cashUuid])[0]["balanceCents"])
            migratedIntegration = connection.execute("SELECT id FROM integrationSecrets WHERE rowid = ?", (integration,)).fetchone()[0]
            self.assertTrue(ledger.isRecordUuid(migratedIntegration))
            retry, created = ledger.submitPendingEntry(connection, migratedIntegration, {**content, "accountId": cashUuid, "categoryId": categoryUuid})
            self.assertEqual((expected["pendingSubmissions", pending["id"]], False), (retry["id"], created))
            retry, created = ledger.submitPendingEntry(connection, migratedIntegration, {**proposedGoal, "goalId": goalUuid})
            self.assertEqual((expected["pendingSubmissions", goalPending["id"]], False), (retry["id"], created))
            self.assertIn(goalUuid, {row[0] for row in connection.execute(
                "SELECT recordId FROM auditEvents WHERE ledgerId = ? AND recordType = 'savingsGoals'", (ledgerId,)
            )})
            self.assertEqual([], connection.execute("PRAGMA foreign_key_check").fetchall())
            for table in ledger.uuidKeyTables:
                self.assertTrue(ledger.recordUsesUuids(connection, table), table)
                self.assertTrue(all(ledger.isRecordUuid(row[0]) for row in connection.execute(f"SELECT id FROM {table}")), table)
            with self.assertRaises(ledger.ValidationError):
                ledger.getAccount(connection, cash)
            with self.assertRaises(ledger.ValidationError):
                ledger.getSelectableCategory(connection, category)
            with self.assertRaises(ledger.ValidationError):
                ledger.readSavingsGoal(connection, goal)
        backup, = (path.parent / "backups").glob("pre-migration-v33-to-v33-*.db")
        with closing(connectDatabase(backup)) as connection:
            self.assertEqual(cash, connection.execute("SELECT id FROM accounts WHERE name='Legacy cash'").fetchone()[0])
            self.assertEqual(category, connection.execute("SELECT id FROM categories WHERE name='Legacy expense'").fetchone()[0])
            self.assertEqual(goal, connection.execute("SELECT id FROM savingsGoals WHERE name='Legacy goal'").fetchone()[0])

    def testBrowserCannotDeleteReplacementAfterAnotherWriterDeletesTheOriginal(self):
        from unittest.mock import patch
        template = ledger.createTemplate(self.connection, "Expense preset", self.cashId, "Purchase", self.categoryId, "4.00")
        originalId = ledger.createSinkingFundPlan(self.connection, template, "monthly", "2026-10-01")
        delete = ledger.deleteSinkingFundPlan

        def replaceBeforeDelete(connection, planId):
            self.assertEqual(originalId, planId)
            delete(self.connection, planId)
            replacementId = ledger.createSinkingFundPlan(self.connection, template, "monthly", "2026-11-01")
            self.assertNotEqual(planId, replacementId)
            return delete(connection, planId)

        with patch("app.deleteSinkingFundPlan", side_effect=replaceBeforeDelete):
            response = self.client.delete(f"/api/sinking-funds/{originalId}", headers=self.browserHeaders)
        self.assertEqual(400, response.status_code, response.get_json())
        self.assertEqual("2026-11-01", self.browser("GET", "/api/budget")["plans"][0]["expectedDate"])

    def testBrowserUuidCannotCrossLedgerOrRebindToAReplacement(self):
        template = ledger.createTemplate(self.connection, "Expense preset", self.cashId, "Purchase", self.categoryId, "4.00")
        plan = ledger.createSinkingFundPlan(self.connection, template, "monthly", "2026-10-01")
        oldId = self.browser("GET", "/api/budget")["plans"][0]["id"]
        self.browser("DELETE", f"/api/sinking-funds/{oldId}")
        self.assertNotEqual(plan, ledger.createSinkingFundPlan(self.connection, template, "monthly", "2026-11-01"))
        newId = self.browser("GET", "/api/budget")["plans"][0]["id"]
        self.assertNotEqual(oldId, newId)
        rejected = self.client.delete(f"/api/sinking-funds/{oldId}", headers=self.browserHeaders)
        self.assertEqual(400, rejected.status_code)
        self.assertEqual(newId, self.browser("GET", "/api/budget")["plans"][0]["id"])

        ownLedger = self.connection.ledgerId
        otherLedger = self.browser("POST", "/api/ledgers", {"name": "Other ledger"})["id"]
        otherCash = self.browser("POST", "/api/accounts", {"name": "Other cash", "accountClass": "cash"}, otherLedger)["id"]
        category = self.browser("GET", "/api/categories", ledgerId=ownLedger)[0]["id"]
        before = self.financialSnapshot()
        rejected = self.client.post("/api/transactions", json={
            "accountId": otherCash, "categoryId": category, "date": "2026-10-05", "description": "Cross-ledger", "amount": "5.00"
        }, headers={**self.browserHeaders, "X-Ledger-ID": ownLedger})
        self.assertEqual(400, rejected.status_code)
        self.assertEqual(before, self.financialSnapshot())


if __name__ == "__main__":
    unittest.main()
