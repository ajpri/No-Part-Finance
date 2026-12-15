from tests.test_support import ownerClient
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

import tests  # Activates production-database isolation before importing the application.
from app import createApp, runApplication
import database as ledger
from database import createAccount, createTransaction
from tests.test_support import createScenarioCategories
from tests.test_support import connectFixtureDatabase as connectDatabase


class ApplicationAssetTests(unittest.TestCase):
    root = Path(__file__).resolve().parents[1]

    @classmethod
    def setUpClass(cls):
        cls.html = (cls.root / "index.html").read_text(encoding="utf-8")
        cls.javascript = (cls.root / "app.js").read_text(encoding="utf-8")
        cls.styles = (cls.root / "styles.css").read_text(encoding="utf-8")

    def testBudgetUsesCompactSortableTableAndEditOnlyDeletion(self):
        self.assertIn('data-budget-sort="nextDate" data-label="Next Date"', self.html)
        for sortKey, label in (("fund", "Fund"), ("amount", "Amount"), ("setAside", "Set Aside"), ("targetToday", "Target on Selected Date")):
            self.assertIn(f'data-budget-sort="{sortKey}" data-label="{label}"', self.html)
        for removedColumn in ('data-label="Frequency"', 'data-label="Payment Account"', 'data-label="Category"'):
            self.assertNotIn(removedColumn, self.html)
        self.assertNotIn('id="sinkingFundDisplayOrder"', self.html)
        self.assertIn('frequency.className = "secondaryText"', self.javascript)
        self.assertIn('Monthly ${dollars(plan.monthlyContributionCents)}', self.javascript)
        self.assertIn('Per paycheck ${plan.perPaycheckContributionCents', self.javascript)
        self.assertIn('id="deleteSinkingFundButton"', self.html)
        self.assertIn('`Permanently delete Budget plan "${plan?.name}"?`', self.javascript)
        self.assertIn('window.confirm(confirmation)', self.javascript)

    def testMonthlyRecurringPlansHaveSeparateCompactSortableTable(self):
        self.assertIn("Monthly Recurring Expenses", self.html)
        for sortKey, label in (("nextDate", "Next Date"), ("expense", "Expense"), ("amount", "Amount")):
            self.assertIn(f'data-monthly-sort="{sortKey}" data-label="{label}"', self.html)
        self.assertIn('<option value="monthly">Monthly</option>', self.html)
        self.assertIn('plan.frequency === "monthly"', self.javascript)
        self.assertIn('plan.accountName, plan.categoryName', self.javascript)
        self.assertLess(self.html.index("Monthly Recurring Expenses"), self.html.index("<h2>Sinking Funds</h2>"))
        self.assertLess(self.html.index('id="totalMonthlyRecurring"'), self.html.index('id="totalReserveTarget"'))

    def testFlexibleMonthlyPlanningLayoutAndExistingWorkflowPrefills(self):
        self.assertLess(self.html.index("Monthly Recurring Expenses"), self.html.index("Flexible Category Budgets"))
        self.assertIn("Monthly Requirement", self.html)
        self.assertIn("Category</th><th class=\"amount\">Monthly Target</th><th class=\"amount\">Three-Month Suggestion", self.html)
        self.assertIn('id="suggestionRounding"', self.html)
        self.assertIn('document.querySelector("#transactionDate").value = localCalendarDate()', self.javascript)
        self.assertIn('document.querySelector("#transferToAccount").value = String(item.accountId)', self.javascript)
        self.assertIn('document.querySelector("#transferDate").value = localCalendarDate()', self.javascript)
        self.assertIn('document.querySelector("#requirementIncome").textContent = dollars(budget.totalExpectedIncomeCents)', self.javascript)

    def testSmartSuggestionsAndBudgetOrganizationAreExposed(self):
        for controlId in ("monthlySuggestionWindow", "quarterlySuggestionWindow", "annualSuggestionWindow", "showAllTemplates"):
            self.assertIn(f'id="{controlId}"', self.html)
        self.assertIn('appendGroup("Suggested", suggested, true)', self.javascript)
        self.assertIn("/api/budget/template-suggestions?date=", self.javascript)
        self.assertIn("Coming Up — Next 7 Days", self.html)
        self.assertIn('id="comingUpRows"', self.html)
        self.assertIn('.positiveAction { background: #34a853;', self.styles)
        for fragment in ("monthly-recurring", "flexible", "payments-income", "sinking-funds"):
            self.assertIn(f'href="#{fragment}"', self.html)
        self.assertIn(".monthlyRequirement strong { font-size: 1.75rem", self.styles)
        self.assertNotIn("Upcoming Annual", self.html + self.javascript)

    def testVersionNextBudgetRefinementsAreRendered(self):
        self.assertIn('id="templatePrefillAmount" type="checkbox" checked', self.html)
        self.assertIn("template.prefillAmount && template.enteredAmountCents", self.javascript)
        self.assertEqual(1, self.html.count('id="newSinkingFundButton"'))
        self.assertNotIn('id="newSinkingFundOnlyButton"', self.html)
        self.assertIn('id="sinkingFundSubmitButton" type="submit">Create Plan', self.html)
        self.assertLess(self.html.index('id="newSinkingFundButton"'), self.html.index('class="budgetNavigation"'))
        self.assertGreater(self.html.index('id="newSinkingFundButton"'), self.html.index('id="budgetSetupMessage"'))

    def testPayoffHelperRequiresEnoughCashInSelectedSourceAccount(self):
        application = (self.root / "app.py").read_text(encoding="utf-8")
        self.assertIn(
            'source["balanceCents"] >= amountCents',
            application,
        )
        overviewLabels = ["Monthly Recurring Expenses", "Flexible Budget Categories", "Monthly Sinking-Fund Contributions", "Planned Debt Payments", "Expected Monthly Income"]
        overview = self.html[self.html.index('class="budgetOverview"'):self.html.index("Coming Up — Next 7 Days")]
        self.assertEqual(sorted(overview.index(label) for label in overviewLabels), [overview.index(label) for label in overviewLabels])
        navigation = self.html[self.html.index('class="budgetNavigation"'):self.html.index('id="budgetMonthlyRecurring"')]
        self.assertLess(navigation.index("#sinking-funds"), navigation.index("#payments-income"))

    def testSimulatorResultsUseResponsiveSummaryAndBalancesRow(self):
        layout = self.html[self.html.index('class="simulatorResultsLayout"'):self.html.index('id="simulatorResultRows"')]
        self.assertLess(layout.index("<h2>Results</h2>"), layout.index("<h3>Projected Account Balances</h3>"))
        self.assertIn("grid-template-columns: minmax(0, 1fr) minmax(18rem, 1fr)", self.styles)
        self.assertIn("@media (max-width: 75rem) { .simulatorResultsLayout { grid-template-columns: minmax(0, 1fr); } }", self.styles)

    def testSimulatorCanExcludeBuffersFromDisplayedCashProjections(self):
        checkbox = '<input id="excludeBufferFromProjectedBalances" type="checkbox"> Exclude buffer from projected balances'
        self.assertIn(checkbox, self.html)
        self.assertLess(self.html.index('id="simulatorResultRows"'), self.html.index(checkbox))
        self.assertIn('#excludeBufferFromProjectedBalances").addEventListener("change",renderSimulatorResults)', self.javascript)
        self.assertIn(".simulatorBufferProjectionOption { align-items: flex-start; margin-top: .5rem; max-width: 100%; width: fit-content; }", self.styles)

    def testSinkingFundDateRefreshWaitsForFocusOrPointerLeave(self):
        self.assertIn('addEventListener("blur",refreshSinkingFundDate)', self.javascript)
        self.assertNotIn('addEventListener("mouseleave",refreshSinkingFundDate)', self.javascript)
        self.assertIn('event.key==="Enter"', self.javascript)
        self.assertIn('#sinkingFundAsOfDate").addEventListener("change",refreshSinkingFundDate)', self.javascript)
        self.assertNotIn('#sinkingFundAsOfDate").addEventListener("change",loadBudget)', self.javascript)
        self.assertIn("value!==loadedSinkingFundDate", self.javascript)

    def testSettingsAccountsIncludesCompactMinimumColumn(self):
        accountSection = self.html[self.html.index('id="settingsAccounts"'):self.html.index('id="settingsCategories"')]
        self.assertIn("Cash Accounts", accountSection)
        self.assertIn("Credit Cards and Loans", accountSection)
        self.assertNotIn("Sort Order", accountSection)
        self.assertEqual(1, self.html.count('id="settingsCashAccountRows"'))
        self.assertEqual(1, self.html.count('id="settingsCreditAccountRows"'))
        self.assertIn('document.querySelector("#settingsCashAccountRows")', self.javascript)
        self.assertIn('document.querySelector("#settingsCreditAccountRows")', self.javascript)
        self.assertNotIn("Display Order", self.html[self.html.index('id="accountDialog"'):self.html.index('id="categoryDialog"')])
        self.assertIn('account.minimumBalanceCents !== null', self.javascript)
        self.assertIn('.minimumColumn { width: 1%; }', self.styles)

    def testAccountSelectorsUseNativeClassGroupsWithoutRedundantSingleClassGroup(self):
        self.assertIn('document.createElement("optgroup")', self.javascript)
        self.assertIn('[["pinned", "Pinned"], ["cash", "Cash"], ["credit", "Credit Cards and Loans"], ["system", "System"]]', self.javascript)
        self.assertIn('const grouped = accountClasses.size > 1', self.javascript)
        self.assertIn('const parent = grouped ? document.createElement("optgroup") : select', self.javascript)
        for selector in ("accountFilter", "transactionAccount", "transferFromAccount", "templateAccount", "plannedPaymentAccount"):
            self.assertIn(f'setAccountOptions(document.querySelector("#{selector}")', self.javascript)
        self.assertIn('setAccountOptions(accountSelect, activeAccountsWith()', self.javascript)
        self.assertIn('simulatorAccountSelect(allowed', self.javascript)

    def testMinimumHelperKeepsStableSpaceAndIgnoresStaleResponses(self):
        self.assertIn("Leave blank or enter $0 to clear.", self.html)
        self.assertIn("requestId !== minimumHelperRequest", self.javascript)
        self.assertIn("helper.replaceChildren(...lines)", self.javascript)
        self.assertIn("#minimumBalanceHelper { min-height: 3.75rem; }", self.styles)

    def testSimulatorRowEditExplainsExecutionAndUsesContextualDeletion(self):
        self.assertIn('id="deleteSimulatorRowButton" class="destructiveButton" type="button">Delete Row</button>', self.html)
        self.assertIn("An executed row represents activity that has already happened", self.html)
        self.assertNotIn('id="simulatorExecutionMessage"', self.html)
        self.assertIn('form.dataset.hasLinkedLedger = row.executedTransactionId ? "true" : "false"', self.javascript)
        self.assertIn('if(form.dataset.hasLinkedLedger==="true")message+=', self.javascript)

    def testSimulatorTransferDropdownUsesShortUiLabel(self):
        self.assertRegex(self.javascript, r'\{\s*id:\s*"transfer",\s*name:\s*"Transfer",\s*active:\s*true\s*\}')
        self.assertNotRegex(self.javascript, r'\{\s*id:\s*"transfer",\s*name:\s*"Transfer / Payment",\s*active:\s*true\s*\}')

    def testConfigurationDeletesUseEditModalAndSolidRedStyle(self):
        for buttonId in ("deleteCategoryButton", "deleteTemplateButton", "deleteSinkingFundButton"):
            self.assertIn(f'id="{buttonId}" class="destructiveButton" type="button" hidden', self.html)
        self.assertNotIn("actions.append(edit, remove)", self.javascript)
        self.assertIn('id="deleteTransactionButton" class="destructiveButton', self.html)
        self.assertIn('id="deleteTransferButton" class="destructiveButton', self.html)
        self.assertIn(".destructiveButton { background: #b3261e;", self.styles)

    def testBackupLinksAndPlatformLaunchersAreIncluded(self):
        self.assertIn('href="/api/package-no-db" download>Download application only</a>', self.html)
        self.assertIn("Download with database includes this ledger's financial history and credential-free user records.", self.html)
        self.assertIn(".packageActions { align-items: flex-start; display: flex; flex-direction: column; font-weight: 400;", self.styles)
        backupSection = self.html[self.html.index("<h3>Database Backup</h3>"):self.html.index("<h3>Application Package</h3>")]
        self.assertLess(backupSection.index("Create a consistent SQLite backup"), backupSection.index("Download Backup"))
        packageSection = self.html[self.html.index("<h3>Application Package</h3>"):self.html.index("</section>", self.html.index("<h3>Application Package</h3>"))]
        self.assertLess(packageSection.index("credential-free user records"), packageSection.index(">Download with database<"))
        windowsLauncher = (self.root / "startWindows.bat").read_text(encoding="utf-8")
        linuxLauncher = (self.root / "startLinux.sh").read_text(encoding="utf-8")
        for launcher in (windowsLauncher, linuxLauncher):
            self.assertIn("requirements.txt", launcher)
            self.assertIn("app.py", launcher)
            self.assertNotIn("finance.db", launcher)
        self.assertIn(".venv\\Scripts\\python.exe", windowsLauncher)
        self.assertIn(".venv/bin/python", linuxLauncher)

    def testSolidUtilizationBadges(self):
        self.assertIn(".utilizationGreen { background:", self.styles)
        self.assertIn(".utilizationYellow { background:", self.styles)
        self.assertIn(".utilizationRed { background:", self.styles)
        self.assertIn("color: #fff", self.styles)

    def testSettingsNavigationWrapsOnNarrowScreens(self):
        self.assertIn(".settingsNavigation { flex-wrap: wrap; }", self.styles)
        self.assertIn(".settingsNavigation a { flex: none; white-space: nowrap; }", self.styles)


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.temporaryDirectory = tempfile.TemporaryDirectory()
        databasePath = Path(self.temporaryDirectory.name) / "nested" / "finance.db"
        self.app = createApp(databasePath)
        self.client = ownerClient(self.app)
        self.databasePath = databasePath
        with closing(connectDatabase(self.databasePath)) as connection:
            createScenarioCategories(connection)

    def tearDown(self):
        self.temporaryDirectory.cleanup()

    def testMissingDatabaseIsCreated(self):
        self.assertTrue(self.databasePath.exists())

    def testEmptyDatabaseGuidesSetupWithoutCreatingCategories(self):
        emptyPath = Path(self.temporaryDirectory.name) / "empty.db"
        emptyClient = ownerClient(createApp(emptyPath))
        self.assertEqual([], emptyClient.get("/api/categories").get_json())
        htmlResponse = emptyClient.get("/")
        javascriptResponse = emptyClient.get("/app.js")
        html = htmlResponse.get_data(as_text=True)
        javascript = javascriptResponse.get_data(as_text=True)
        htmlResponse.close()
        javascriptResponse.close()
        self.assertIn('href="/settings#accounts"', html)
        self.assertIn('href="/settings#categories"', html)
        self.assertIn("Templates, reimbursement, Credit Accounts, Budget, and Simulator are optional", html)
        self.assertIn("Ask the Owner", html)
        self.assertIn("activeAccountsWith().length === 0", javascript)
        self.assertIn("selectableCategoriesWith().length === 0", javascript)
        self.assertNotIn("accounts.length > 0 && categories.length > 0", javascript)

    def testDescriptionSuggestionsRankAndLimitSavedOriginalDescriptions(self):
        with closing(connectDatabase(self.databasePath)) as connection:
            accountId = createAccount(connection, "Suggestion Cash", "cash")
            categoryId = ledger.createCategory(connection, "Suggestion Expenses")
            descriptions = [
                ("2026-01-01", "Local MCD kiosk"),
                ("2026-07-03", "Local MCD snacks"),
                ("2026-02-03", "Mc-DONALD'S"),
                ("2026-04-01", "McDonald's"),
                ("2026-04-01", "McDermott"),
                ("2026-01-02", "M.C.D. Supply"),
                ("2026-01-03", "McDeli"),
                ("2026-01-01", "McDrive"),
                ("2026-01-01", "7-Eleven"),
                ("2026-02-02", "In-N-Out"),
                ("2026-02-03", "Burger King"),
            ]
            for day, description in descriptions:
                createTransaction(connection, accountId, day, description, categoryId, "1.00")

        def search(typed):
            response = self.client.get("/api/description-suggestions", query_string={"q": typed})
            self.assertEqual(200, response.status_code)
            return response.get_json()

        self.assertEqual(["McDermott", "McDonald's", "McDeli", "M.C.D. Supply"], search("m.C-d"))
        self.assertEqual(["In-N-Out"], search("in"))
        self.assertEqual(["In-N-Out"], search("I-N"))
        self.assertEqual([], search("king"))
        self.assertEqual(["Mc-DONALD'S"], search("McDonald's"))
        self.assertEqual(["7-Eleven"], search("7 e"))
        self.assertEqual([], search("m!"))
        self.assertEqual([], search("anything else"))

    def testDescriptionSuggestionsRequireAuthenticationAndUseTheSelectedLedger(self):
        from users import createOwner
        with closing(connectDatabase(self.databasePath)) as connection:
            foreignOwner = createOwner(connection, "Another user", "another user password", firstName="Another")
            foreignLedgerId = connection.execute("SELECT ledgerId FROM ledgerAccess WHERE userId = ?", (foreignOwner,)).fetchone()[0]
            ledger.bindLedger(connection, foreignLedgerId)
            accountId = createAccount(connection, "Private Cash", "cash")
            categoryId = ledger.createCategory(connection, "Private expenses")
            createTransaction(connection, accountId, "2026-04-01", "Private Store", categoryId, "1.00")

        endpoint = "/api/description-suggestions"
        self.assertEqual(401, self.app.test_client().get(endpoint, query_string={"q": "Private"}).status_code)
        self.assertEqual([], self.client.get(endpoint, query_string={"q": "Private"}).get_json())
        self.assertEqual(403, self.client.get(endpoint, query_string={"q": "Private", "ledger": foreignLedgerId}).status_code)

    def testMissingTransactionCategoryReturnsAnActionableErrorWithoutWrites(self):
        account = self.client.post("/api/accounts", json={"name": "Checking", "accountClass": "cash"})
        entry = {"accountId": account.get_json()["id"], "date": "2026-11-24", "description": "Purchase", "amount": "8.11"}
        with closing(connectDatabase(self.databasePath)) as connection:
            before = list(connection.iterdump())
            for category in ({}, {"categoryId": None}, {"categoryId": ""}):
                with self.subTest(category=category):
                    response = self.client.post("/api/transactions", json={**entry, **category})
                    self.assertEqual(400, response.status_code)
                    self.assertEqual({"error": "Choose a category.", "field": "categoryId"}, response.get_json())
            for category in ({}, {"categoryId": None}, {"categoryId": ""}, {"categoryId": 0}):
                with self.subTest(category=category, pending=True):
                    pending = {**entry, "submissionId": "missing-category", "pinned": False, **category}
                    response = self.client.post("/api/pending/manual", json=pending)
                    self.assertEqual(400, response.status_code)
                    self.assertEqual({"error": "Choose a category.", "field": "categoryId"}, response.get_json())
            self.assertEqual(before, list(connection.iterdump()))

    def testEntryErrorsIdentifyFieldsAndPendingRetriesAreSafe(self):
        fromAccount = self.client.post("/api/accounts", json={"name": "Checking", "accountClass": "cash"}).get_json()["id"]
        toAccount = self.client.post("/api/accounts", json={"name": "Savings", "accountClass": "cash"}).get_json()["id"]
        expense = self.client.post("/api/categories", json={"name": "Claims", "offerReimbursement": True}).get_json()["id"]
        income = self.client.post("/api/categories", json={"name": "Reimbursement", "reportingRole": "income"}).get_json()["id"]
        self.assertEqual(200, self.client.put("/api/settings/reimbursement-category", json={"categoryId": income}).status_code)
        entry = {"accountId": fromAccount, "date": "2026-11-24", "description": "Purchase",
                 "categoryId": expense, "amount": "8.00 + 0.11"}
        reimbursement = {"accountId": toAccount, "date": entry["date"], "description": "Claim", "amount": "abc"}
        response = self.client.post("/api/transactions", json={
            **entry, "alsoLogReimbursement": True, "reimbursement": reimbursement,
        })
        self.assertEqual(400, response.status_code)
        self.assertEqual("reimbursement.amount", response.get_json()["field"])
        self.assertIn("Reimbursement Amount", response.get_json()["error"])

        bulk = self.client.post("/api/transactions/bulk", json={"rows": [entry, {**entry, "accountId": ""}]})
        self.assertEqual(400, bulk.status_code)
        self.assertEqual([{"row": 2, "field": "accountId", "error": "Choose an account."}], bulk.get_json()["rows"])
        self.assertEqual([], self.client.get("/api/transactions?period=all").get_json())

        pending = {"submissionId": "entry-retry", **entry, "pinned": False}
        first = self.client.post("/api/pending/manual", json=pending)
        retry = self.client.post("/api/pending/manual", json=pending)
        changed = self.client.post("/api/pending/manual", json={**pending, "amount": "8.11"})
        self.assertEqual((201, 200, 409), (first.status_code, retry.status_code, changed.status_code))
        self.assertEqual(first.get_json(), retry.get_json())
        self.assertEqual("pendingAlreadySubmitted", changed.get_json()["code"])

        transfer = {"type": "transfer", "submissionId": "transfer-retry", "date": entry["date"],
                    "description": "Transfer", "amount": "5.00", "fromAccountId": fromAccount, "toAccountId": 9999}
        response = self.client.post("/api/pending/manual", json=transfer)
        self.assertEqual(400, response.status_code)
        self.assertEqual({"error": "To Account is unavailable.", "field": "toAccountId"}, response.get_json())

    def testBudgetSettingsAreValidatedAndWrittenTogether(self):
        path = "/api/settings/budget"
        settings = {"paychecksPerYear": "26", "suggestionRounding": "5", "monthlyDays": "3",
                    "quarterlyMonths": "1", "annualMonths": "3"}
        self.assertEqual(200, self.client.put(path, json=settings).status_code)
        before = self.client.get("/api/settings").get_json()
        invalid = self.client.put(path, json={**settings, "paychecksPerYear": "30", "suggestionRounding": "abc"})
        self.assertEqual(400, invalid.status_code)
        self.assertEqual("suggestionRounding", invalid.get_json()["field"])
        self.assertEqual(before, self.client.get("/api/settings").get_json())
        updated = self.client.put(path, json={**settings, "paychecksPerYear": "30", "suggestionRounding": ""})
        self.assertEqual(200, updated.status_code)
        after = self.client.get("/api/settings").get_json()
        self.assertEqual("30", after["paychecksPerYear"])
        self.assertNotIn("suggestionRoundingCents", after)

    def testFreshOrdinaryEntryPreservesOpeningBalanceSignsAndRestart(self):
        emptyPath = Path(self.temporaryDirectory.name) / "first-use.db"
        application = createApp(emptyPath)
        client = ownerClient(application)
        accountResponse = client.post("/api/accounts", json={"name": "Example Checking", "accountClass": "cash", "openingBalance": "500.00"})
        self.assertEqual(201, accountResponse.status_code)
        accountId = accountResponse.get_json()["id"]
        report = client.get("/api/dashboard").get_json()
        self.assertEqual(50000, report["accounts"][0]["balanceCents"])
        self.assertEqual([], report["recentTransactions"])
        self.assertEqual(0, report["incomeCents"])
        self.assertEqual(0, report["expensesCents"])
        expenseResponse = client.post("/api/categories", json={"name": "Groceries", "reportingRole": "expense"})
        self.assertEqual(201, expenseResponse.status_code)
        expenseId = expenseResponse.get_json()["id"]
        enteredDate = date.today().isoformat()
        expenseResponse = client.post("/api/transactions", json={"accountId": accountId, "date": enteredDate, "description": "Example food", "categoryId": expenseId, "amount": "12.50"})
        self.assertEqual(201, expenseResponse.status_code)
        incomeResponse = client.post("/api/categories", json={"name": "Paycheck", "reportingRole": "income"})
        self.assertEqual(201, incomeResponse.status_code)
        incomeId = incomeResponse.get_json()["id"]
        incomeResponse = client.post("/api/transactions", json={"accountId": accountId, "date": enteredDate, "description": "Example pay", "categoryId": incomeId, "amount": "100.00"})
        self.assertEqual(201, incomeResponse.status_code)
        restartedClient = ownerClient(createApp(emptyPath))
        report = restartedClient.get("/api/dashboard").get_json()
        self.assertEqual(58750, report["accounts"][0]["balanceCents"])
        self.assertEqual(1250, report["expensesCents"])
        self.assertEqual(10000, report["incomeCents"])
        self.assertEqual(8750, report["netCents"])
        self.assertEqual([], restartedClient.get("/api/templates").get_json())
        with closing(connectDatabase(emptyPath)) as connection:
            self.assertEqual([-1250, 10000], [row[0] for row in connection.execute("SELECT amountCents FROM transactions ORDER BY rowid")])
            self.assertEqual(50000, connection.execute("SELECT balanceOffsetCents FROM accounts WHERE id = ?", (accountId,)).fetchone()[0])
            self.assertEqual("ok", connection.execute("PRAGMA integrity_check").fetchone()[0])
            self.assertEqual([], connection.execute("PRAGMA foreign_key_check").fetchall())

    def testMinimalIndependentConfigurationSupportsAllOrdinaryEntrySigns(self):
        minimalPath = Path(self.temporaryDirectory.name) / "minimal-independent.db"
        application = createApp(minimalPath)
        client = ownerClient(application)
        with closing(connectDatabase(minimalPath)) as connection:
            def assertOptionalConfigurationAbsent():
                self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM accounts WHERE accountClass = 'credit'").fetchone()[0])
                self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM transactionTemplates").fetchone()[0])
                self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM sinkingFundPlans").fetchone()[0])
                self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM flexibleCategoryBudgets").fetchone()[0])
                self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM expectedIncomePlans").fetchone()[0])
                self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM plannedCreditPayments").fetchone()[0])
                self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM simulatorPlans").fetchone()[0])
                self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM simulatorRows").fetchone()[0])
                self.assertIsNone(connection.execute("SELECT value FROM applicationSettings WHERE key = 'reimbursementCategoryId'").fetchone())

            assertOptionalConfigurationAbsent()
            self.assertEqual([], client.get("/api/categories").get_json())
            self.assertEqual([], client.get("/api/dashboard").get_json()["recentTransactions"])
            response = client.post("/api/accounts", json={"name": "財布 <fictional>", "accountClass": "cash", "openingBalance": "100.00"})
            self.assertEqual(201, response.status_code)
            accountId = response.get_json()["id"]
            categoryIds = {}
            for role, name in [("expense", "Salary-shaped label"), ("income", "Shopping-shaped label")]:
                response = client.post("/api/categories", json={"name": name, "reportingRole": role})
                self.assertEqual(201, response.status_code)
                categoryIds[role] = response.get_json()["id"]
            expectedLedger = []
            expectedDisplay = []
            for index, (role, amount, ledgerCents, displayCents) in enumerate([
                ("expense", "12.50", -1250, 1250),
                ("expense", "-2.50", 250, -250),
                ("income", "40.00", 4000, 4000),
                ("income", "-5.00", -500, -500),
            ]):
                response = client.post("/api/transactions", json={"accountId": accountId, "date": "2026-10-01", "description": f"Independent ordinary entry {index}", "categoryId": categoryIds[role], "amount": amount})
                self.assertEqual(201, response.status_code, response.get_json())
                expectedLedger.append(ledgerCents)
                expectedDisplay.append(displayCents)
            assertOptionalConfigurationAbsent()
            restarted = ownerClient(createApp(minimalPath))
            report = restarted.get("/api/dashboard?period=custom&startDate=2026-10-01&endDate=2026-10-01").get_json()
            self.assertEqual((1000, 3500, 2500), tuple(report[key] for key in ("expensesCents", "incomeCents", "netCents")))
            self.assertEqual(12500, next(account for account in report["accounts"] if account["id"] == accountId)["balanceCents"])
            historyResponse = restarted.get("/api/transactions?period=all")
            self.assertEqual(200, historyResponse.status_code)
            events = sorted(historyResponse.get_json(), key=lambda event: event["description"])
            self.assertEqual(expectedDisplay, [event["displayAmountCents"] for event in events])
            self.assertEqual(expectedLedger, [row[0] for row in connection.execute("SELECT amountCents FROM transactions ORDER BY rowid")])
            self.assertEqual(10000, connection.execute("SELECT balanceOffsetCents FROM accounts WHERE id = ?", (accountId,)).fetchone()[0])
            self.assertEqual(1, connection.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            assertOptionalConfigurationAbsent()
            self.assertEqual("ok", connection.execute("PRAGMA integrity_check").fetchone()[0])
            self.assertEqual([], connection.execute("PRAGMA foreign_key_check").fetchall())

    def testBasicPagesAndAssetsLoad(self):
        for path in ("/", "/transactions", "/settings", "/styles.css", "/app.js"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(200, response.status_code)
                response.close()

    def testSharedDocumentSeparatesApplicationAndAuthenticationResponses(self):
        visitor = self.app.test_client()
        signIn = visitor.get("/sign-in").get_data(as_text=True)
        self.assertIn("<title>No Part Finance — Sign In</title>", signIn)
        self.assertIn('src="/authentication.js"', signIn)
        self.assertIn('name="csrfToken"', signIn)
        self.assertNotIn('id="dashboardPage"', signIn)
        self.assertNotIn('src="/app.js', signIn)

        for path, screen in (
            ("/", "Dashboard"), ("/new-transaction", "Dashboard"), ("/new-transfer", "Dashboard"),
            ("/transactions", "Transactions"), ("/budget", "Budget"), ("/simulator", "Simulator"),
            ("/pending", None), ("/settings", "Settings"),
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(200, response.status_code)
                html = response.get_data(as_text=True)
                pageTitle = f"No Part Finance - {screen}" if screen else "No Part Finance"
                self.assertIn(f"<title>{pageTitle}</title>", html)
                if screen:
                    self.assertIn(f'<h1 class="printOnly">{pageTitle}</h1>', html)
                self.assertIn('id="dashboardPage"', html)
                self.assertIn('src="/app.js?v=26.12.15"', html)
                self.assertNotIn("Release History", html)
                self.assertNotIn('src="/authentication.js"', html)
                self.assertNotIn('name="csrfToken"', html)
                self.assertNotIn('action="/sign-in"', html)
                for marker in ("{{", "{%", "__APPLICATION_VERSION__"):
                    self.assertNotIn(marker, html)

        self.app.config["PLATFORM_CONFIGURATION"]["pwaOfflineEnabled"] = True
        offline = visitor.get("/offline-shell")
        self.assertEqual(200, offline.status_code)
        self.assertEqual(self.client.get("/").get_data(), offline.get_data())
        self.assertEqual(302, visitor.get("/").status_code)
        with visitor.get("/docs") as documentation:
            self.assertEqual(200, documentation.status_code)
            self.assertIn("No Part Finance Integration API", documentation.get_data(as_text=True))

    def testHealthReportsSchemaVersion(self):
        response = self.client.get("/health")
        self.assertEqual(200, response.status_code)
        self.assertEqual(
            {"applicationVersion": "26.12.15", "schemaVersion": 33, "status": "ok"},
            response.get_json(),
        )

    def testApplicationIdentityIsExposedFromOneVersionValue(self):
        details = self.client.get("/api/application").get_json()
        self.assertEqual({"name": "No Part Finance", "version": "26.12.15"}, details)
        response = self.client.get("/")
        html = response.get_data(as_text=True)
        response.close()
        self.assertIn("<title>No Part Finance - Dashboard</title>", html)
        self.assertIn('id="applicationVersion"', html)

    def testAccountBalanceReadsPreserveHistoryFiltersMetadataAndHelpers(self):
        connection = connectDatabase(self.databasePath)
        self.addCleanup(connection.close)
        expense = connection.execute("SELECT id FROM categories WHERE name = 'Wants'").fetchone()[0]
        income = connection.execute("SELECT id FROM categories WHERE reportingRole = 'income'").fetchone()[0]
        external = connection.execute("SELECT id FROM accounts WHERE systemIdentity = 'external'").fetchone()[0]
        cash = createAccount(connection, "z Cash", "cash", openingBalance="100.00", pinnedForSelection=True)
        emptyCash = createAccount(connection, "Alpha cash", "cash")
        archived = createAccount(connection, "Old cash", "cash", openingBalance="50.00")
        card = createAccount(connection, "Card", "credit", "Credit Card", openingBalance="20.00", creditLimit="100.00")
        loan = createAccount(connection, "Loan", "credit", "Personal Loan", openingBalance="30.00")
        overpaid = createAccount(connection, "Overpaid", "credit", "Credit Card")
        zeroCard = createAccount(connection, "Zero card", "credit", "Credit Card")
        createTransaction(connection, cash, "1999-01-01", "Old purchase", expense, "17.27")
        createTransaction(connection, cash, "2099-01-01", "Future income", income, "20.00")
        createTransaction(connection, card, "2099-01-01", "Future purchase", expense, "5.00")
        createTransaction(connection, card, "1999-01-01", "Old refund", expense, "-1.00")
        createTransaction(connection, overpaid, "2099-01-01", "Credit refund", expense, "-10.00")
        createTransaction(connection, archived, "1999-01-01", "Archived history", expense, "1.23")
        ledger.createTransfer(connection, "2099-01-01", external, cash, "50.00", "Boundary transfer")
        ledger.updateAccount(connection, archived, "Old cash", "cash", active=False)
        ledger.setPaychecksPerYear(connection, "24")
        template = ledger.createTemplate(connection, "Annual", cash, "Annual expense", expense, "1200.00")
        ledger.createSinkingFundPlan(connection, template, "yearly", "2028-02-29")
        def snapshot():
            return tuple(tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id"))
                         for table in ("accounts", "transactions", "auditEvents", "sinkingFundPlans"))
        before = snapshot()
        response = self.client.get("/api/accounts")
        self.assertEqual(200, response.status_code)
        catalogue = response.get_json()
        self.assertEqual([emptyCash, archived, cash, card, loan, overpaid, zeroCard, external], [row["id"] for row in catalogue])
        expectedBalances = {emptyCash: 0, archived: 4877, cash: 15273, card: -2400, loan: -3000, overpaid: 1000, zeroCard: 0, external: -5000}
        self.assertEqual(expectedBalances, {row["id"]: row["balanceCents"] for row in catalogue})
        self.assertTrue(all(type(row["balanceCents"]) is int for row in catalogue))
        self.assertEqual([0, 4, 6, 1, 3, 5, 7, 2], [row["selectorOrder"] for row in catalogue])
        accountColumns = {row["name"] for row in connection.execute("PRAGMA table_info(accounts)")}
        for row in catalogue:
            self.assertEqual(accountColumns | {"balanceCents", "selectorOrder", "defaultTransferDescription"}, set(row))
            self.assertIs(type(row["pinnedForSelection"]), bool)
        self.assertTrue(next(row for row in catalogue if row["id"] == cash)["pinnedForSelection"])
        dashboard = self.client.get("/api/dashboard?period=custom&startDate=2000-01-01&endDate=2000-01-31").get_json()
        self.assertEqual([emptyCash, cash, card, loan, overpaid, zeroCard], [row["id"] for row in dashboard["accounts"]])
        self.assertEqual({key: value for key, value in expectedBalances.items() if key not in (archived, external)}, {row["id"]: row["balanceCents"] for row in dashboard["accounts"]})
        self.assertEqual((0, 0), (dashboard["expensesCents"], dashboard["incomeCents"]))
        self.assertEqual(4400, dashboard["totalCreditBalanceCents"])
        for source, destination, expected in (
            (cash, card, {"eligible": True, "amountCents": 2400, "label": "Use $24.00 (Payoff)", "kind": "payoff"}),
            (cash, loan, {"eligible": True, "amountCents": 3000, "label": "Use $30.00 (Payoff)", "kind": "payoff"}),
            (emptyCash, cash, {"eligible": True, "amountCents": 5000, "label": "Use $50.00 (Sinking Fund per paycheck)", "kind": "sinkingFund"}),
            (emptyCash, card, {"eligible": False}), (card, loan, {"eligible": False}),
            (cash, zeroCard, {"eligible": False}), (cash, overpaid, {"eligible": False}),
            (cash, archived, {"eligible": False}), (archived, card, {"eligible": False}),
            (cash, external, {"eligible": False}), (external, card, {"eligible": False}),
            (cash, 999999, {"eligible": False}), ("bad", card, {"eligible": False}),
        ):
            with self.subTest(source=source, destination=destination):
                response = self.client.get(f"/api/transfer-amount-helper?fromAccountId={source}&toAccountId={destination}")
                self.assertEqual(200, response.status_code)
                self.assertEqual(expected, response.get_json())
        self.assertEqual({"eligible": False}, self.client.get(f"/api/transfer-amount-helper?fromAccountId={cash}&toAccountId={card}&editing=true").get_json())
        self.assertEqual(before, snapshot(), "Balance reads and amount helpers must not change financial records or audits")

    def testAccountsUseAuthoritativeAlphabeticalClassGroupsAndPreserveStoredOrder(self):
        with closing(connectDatabase(self.databasePath)) as connection:
            zCashId = createAccount(connection, "z Cash", "cash", "checking", displayOrder=-20)
            alphaCashId = createAccount(connection, "Alpha cash", "cash", "savings", displayOrder=90)
            alphaCreditId = createAccount(connection, "alpha Card", "credit", "Credit Card", displayOrder=-50)
            betaCreditId = createAccount(connection, "Beta Loan", "credit", "Personal Loan", displayOrder=1)
        accounts = self.client.get("/api/accounts").get_json()
        self.assertEqual([alphaCashId, zCashId, alphaCreditId, betaCreditId], [account["id"] for account in accounts if account["accountClass"] != "system"])
        dashboardAccounts = self.client.get("/api/dashboard").get_json()["accounts"]
        self.assertEqual(
            [alphaCashId, zCashId, alphaCreditId, betaCreditId],
            [account["id"] for account in dashboardAccounts],
        )
        response = self.client.patch(
            f"/api/accounts/{alphaCashId}",
            json={"name": "Alpha renamed", "accountClass": "cash", "accountSubtype": "savings", "active": True,
                  "creditLimit": "", "utilizationWarning": "", "minimumBalance": "", "minimumCautionPercent": "25"},
        )
        self.assertEqual(200, response.status_code)
        with closing(connectDatabase(self.databasePath)) as connection:
            storedOrder = connection.execute("SELECT displayOrder FROM accounts WHERE id = ?", (alphaCashId,)).fetchone()[0]
        self.assertEqual(90, storedOrder)

    def testTemplatesUseCaseInsensitiveAlphabeticalNames(self):
        def create(name):
            response = self.client.post("/api/templates", json={"name": name})
            self.assertEqual(201, response.status_code)
            return response.get_json()["id"]

        zebra = create("zebra")
        alpha = create("alpha")
        uppercaseAlpha = create("Alpha")
        beta = create("Beta")

        def listOrder():
            response = self.client.get("/api/templates")
            self.assertEqual(200, response.status_code)
            self.assertTrue(all("displayOrder" not in template for template in response.get_json()))
            return [template["id"] for template in response.get_json()]

        self.assertEqual([alpha, uppercaseAlpha, beta, zebra], listOrder())
        response = self.client.patch(f"/api/templates/{zebra}", json={"name": "Aardvark"})
        self.assertEqual(200, response.status_code)
        self.assertEqual([zebra, alpha, uppercaseAlpha, beta], listOrder())

    def testTemplatePrefillAmountPersistsThroughApi(self):
        with closing(connectDatabase(self.databasePath)) as connection:
            accountId = createAccount(connection, "Template account", "cash")
            categoryId = connection.execute("SELECT id FROM categories WHERE name = ?", ("Wants",)).fetchone()[0]
        response = self.client.post("/api/templates", json={"name": "No amount prefill", "accountId": accountId, "description": "Variable bill", "categoryId": categoryId, "amount": "25.00", "prefillAmount": False})
        self.assertEqual(201, response.status_code)
        template = next(item for item in self.client.get("/api/templates").get_json() if item["name"] == "No amount prefill")
        self.assertEqual(2500, template["enteredAmountCents"])
        self.assertEqual(0, template["prefillAmount"])

    def testBudgetSuggestionSettingsDefaultsAndValidation(self):
        settings = self.client.get("/api/settings").get_json()
        self.assertEqual("3", settings["monthlySuggestionWindowDays"])
        self.assertEqual("1", settings["quarterlySuggestionWindowMonths"])
        self.assertEqual("3", settings["annualSuggestionWindowMonths"])
        invalid = self.client.put("/api/settings/budget-suggestion-windows", json={"monthlyDays": -1, "quarterlyMonths": 1, "annualMonths": 3})
        self.assertEqual(400, invalid.status_code)

    def testDatabaseStatusCountsLedgerRowsAndAllAccounts(self):
        with closing(connectDatabase(self.databasePath)) as connection:
            firstAccountId = createAccount(connection, "Active", "cash")
            secondAccountId = createAccount(connection, "Archived", "cash")
            wantsId = connection.execute("SELECT id FROM categories WHERE name = ?", ("Wants",)).fetchone()[0]
            createTransaction(connection, firstAccountId, "2026-08-23", "Expense", wantsId, "10.00")
        transfer = self.client.post("/api/transfers", json={"date": "2026-08-23", "fromAccountId": firstAccountId, "toAccountId": secondAccountId, "amount": "5.00", "description": "Transfer"})
        self.assertEqual(201, transfer.status_code)
        with closing(connectDatabase(self.databasePath)) as connection:
            connection.execute("UPDATE accounts SET active = 0 WHERE id = ?", (secondAccountId,))
            connection.commit()
        modifiedBefore = self.databasePath.stat().st_mtime_ns
        status = self.client.get("/api/system/database-status").get_json()
        modifiedAfter = self.databasePath.stat().st_mtime_ns
        self.assertEqual(3, status["transactionCount"])
        self.assertEqual(3, status["accountCount"])
        self.assertEqual(33, status["schemaVersion"])
        self.assertRegex(status["modifiedLocal"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
        self.assertEqual(modifiedBefore, modifiedAfter)

    def testDevelopmentServerBindsToAllInterfacesByDefault(self):
        with patch("app.createHttpServer") as createServer, patch("users.input") as setupInput:
            runApplication(self.app)
        createServer.assert_called_once_with(self.app, "0.0.0.0", 5000)
        setupInput.assert_not_called()
        applicationSource = (Path(__file__).resolve().parents[1] / "app.py").read_text()
        self.assertNotIn("FINANCE_HOST", applicationSource)

    def testThisMonthIncludesFutureDatesAndSortingIsDeterministic(self):
        with closing(connectDatabase(self.databasePath)) as connection:
            accountId = createAccount(connection, "Checking", "cash", "checking")
            wantsId = connection.execute("SELECT id FROM categories WHERE name = 'Wants'").fetchone()[0]
            monthEnd = date.today().replace(day=__import__("calendar").monthrange(date.today().year, date.today().month)[1]).isoformat()
            createTransaction(connection, accountId, monthEnd, "zeta", wantsId, "2.00")
            createTransaction(connection, accountId, date.today().isoformat(), "Alpha", wantsId, "1.00")
        thisMonth = self.client.get("/api/transactions?period=thisMonth").get_json()
        self.assertIn(monthEnd, [row["date"] for row in thisMonth])
        ascending = self.client.get("/api/transactions?period=all&sort=description&direction=asc").get_json()
        self.assertEqual(["Alpha", "zeta"], [row["description"] for row in ascending])
        descending = self.client.get("/api/transactions?period=all&sort=amount&direction=desc").get_json()
        self.assertEqual([-200, -100], [row["amountCents"] for row in descending])

    def testNewRouteAndTransactionTypeFilter(self):
        visitor = self.app.test_client()
        for path in ("/new-transaction", "/new-transfer"):
            with self.subTest(path=path):
                self.assertEqual("/sign-in", visitor.get(path).headers["Location"])
                with self.client.get(path) as entry:
                    self.assertEqual(200, entry.status_code)
                    self.assertIn('id="dashboardPage"', entry.get_data(as_text=True))
        for path in ("/new", "/new/transactions", "/new/offline-shell", "/new.css"):
            self.assertEqual(404, self.client.get(path).status_code)
        with closing(connectDatabase(self.databasePath)) as connection:
            cash = createAccount(connection, "Cash", "cash")
            savings = createAccount(connection, "Savings", "cash")
            wants = connection.execute("SELECT id FROM categories WHERE name = 'Wants'").fetchone()[0]
            createTransaction(connection, cash, "2026-08-01", "Expense", wants, "1.00")
            from database import createTransfer
            createTransfer(connection, "2026-08-02", cash, savings, "2.00", "Move")
        ordinary = self.client.get("/api/transactions?period=all&type=transactions").get_json()
        transfers = self.client.get("/api/transactions?period=all&type=transfers").get_json()
        self.assertEqual([None], [row["transferId"] for row in ordinary])
        self.assertEqual(1, len(transfers))
        self.assertTrue(all(row["transferId"] for row in transfers))


if __name__ == "__main__":
    unittest.main()
