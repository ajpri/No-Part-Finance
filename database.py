"""Shared SQLite schema and initialization for the application.

Balances are derived from an account offset plus its transaction amounts. Money is
stored only as integer cents.
"""

import hashlib
import sqlite3
import tempfile
import logging
import re
import json
import secrets
import time
import unicodedata
from calendar import monthrange
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from uuid import uuid4


schemaVersion = 33

ledgerCurrencyOptions = {
    "USD": ("US dollar", "$"),
    "CAD": ("Canadian dollar", "CA$"),
    "EUR": ("Euro", "€"),
    "GBP": ("British pound", "£"),
    "AUD": ("Australian dollar", "A$"),
    "NZD": ("New Zealand dollar", "NZ$"),
    "CHF": ("Swiss franc", "CHF "),
    "MXN": ("Mexican peso", "MX$"),
}
ledgerLocaleOptions = {
    "en-US": ("English (United States)", ",", ".", False),
    "en-GB": ("English (United Kingdom)", ",", ".", False),
    "en-CA": ("English (Canada)", ",", ".", False),
    "en-AU": ("English (Australia)", ",", ".", False),
    "de-DE": ("German (Germany)", ".", ",", True),
    "fr-FR": ("French (France)", "\u202f", ",", True),
}
ledgerPreferenceDefaults = {"displayCurrency": "USD", "fiscalYearStartMonth": 1, "locale": "en-US"}


class ValidationError(ValueError):
    def __init__(self, message, *, field=None, code=None, rows=None, rowId=None):
        super().__init__(message)
        self.field = field
        self.code = code
        self.rows = rows
        self.rowId = rowId

securitySchemaSql = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL UNIQUE CHECK (role IN ('owner', 'auditor')),
    username TEXT NOT NULL,
    usernameKey TEXT NOT NULL UNIQUE,
    passwordHash TEXT NOT NULL,
    authVersion INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS integrationSecrets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL CHECK (length(trim(label)) > 0),
    secret TEXT NOT NULL UNIQUE,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);
CREATE TABLE IF NOT EXISTS pendingSubmissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    integrationId INTEGER NOT NULL REFERENCES integrationSecrets(id) ON DELETE RESTRICT,
    submissionId TEXT NOT NULL,
    originalContent TEXT NOT NULL,
    reviewContent TEXT,
    reviewVersion INTEGER NOT NULL DEFAULT 0 CHECK (reviewVersion >= 0),
    originalRole TEXT NOT NULL CHECK (originalRole IN ('income', 'expense')),
    status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending', 'Approved', 'Rejected')),
    transactionId INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    UNIQUE(integrationId, submissionId)
);
CREATE INDEX IF NOT EXISTS pendingStatusIndex ON pendingSubmissions(status, id);
"""

schemaSql = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    accountClass TEXT NOT NULL CHECK (accountClass IN ('cash', 'credit', 'system')),
    accountSubtype TEXT CHECK (
        (accountClass = 'cash' AND (accountSubtype IS NULL OR accountSubtype IN ('checking', 'savings', 'other')))
        OR (accountClass = 'credit' AND (accountSubtype IS NULL OR accountSubtype IN ('Credit Card', 'Personal Loan', 'Other')))
        OR (accountClass = 'system' AND accountSubtype IS NULL)
    ),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    displayOrder INTEGER NOT NULL DEFAULT 0,
    balanceOffsetCents INTEGER NOT NULL DEFAULT 0 CHECK (typeof(balanceOffsetCents) = 'integer')
    ,creditLimitCents INTEGER CHECK (creditLimitCents IS NULL OR (typeof(creditLimitCents) = 'integer' AND creditLimitCents > 0))
    ,minimumBalanceCents INTEGER CHECK (minimumBalanceCents IS NULL OR (typeof(minimumBalanceCents) = 'integer' AND minimumBalanceCents > 0))
    ,minimumCautionPercent INTEGER CHECK (minimumCautionPercent IS NULL OR (typeof(minimumCautionPercent) = 'integer' AND minimumCautionPercent >= 0))
    ,utilizationWarningBasisPoints INTEGER CHECK (utilizationWarningBasisPoints IS NULL OR (typeof(utilizationWarningBasisPoints) = 'integer' AND utilizationWarningBasisPoints BETWEEN 1 AND 10000))
    ,systemIdentity TEXT UNIQUE CHECK (systemIdentity IS NULL OR systemIdentity = 'external')
    ,CHECK (accountClass != 'system' OR (systemIdentity = 'external' AND name = 'External' AND active = 1 AND balanceOffsetCents = 0 AND creditLimitCents IS NULL AND minimumBalanceCents IS NULL AND minimumCautionPercent IS NULL AND utilizationWarningBasisPoints IS NULL))
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    parentCategoryId INTEGER REFERENCES categories(id) ON DELETE RESTRICT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    displayOrder INTEGER NOT NULL DEFAULT 0,
    offerReimbursement INTEGER NOT NULL DEFAULT 0 CHECK (offerReimbursement IN (0, 1)),
    reportingRole TEXT NOT NULL DEFAULT 'expense' CHECK (reportingRole IN ('expense', 'income')),
    CHECK (parentCategoryId IS NULL OR parentCategoryId != id)
);

CREATE TABLE IF NOT EXISTS applicationSettings (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY,
    accountId INTEGER NOT NULL REFERENCES accounts(id) ON DELETE RESTRICT,
    date TEXT NOT NULL CHECK (
        length(date) = 10
        AND date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND date(date, '+0 days') = date
    ),
    description TEXT NOT NULL CHECK (length(trim(description)) > 0),
    amountCents INTEGER NOT NULL CHECK (typeof(amountCents) = 'integer'),
    categoryId INTEGER REFERENCES categories(id) ON DELETE RESTRICT,
    transferId TEXT,
    pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1))
);

CREATE TABLE IF NOT EXISTS transactionTemplates (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    accountId INTEGER REFERENCES accounts(id) ON DELETE RESTRICT,
    description TEXT CHECK (description IS NULL OR length(trim(description)) > 0),
    categoryId INTEGER REFERENCES categories(id) ON DELETE RESTRICT,
    enteredAmountCents INTEGER CHECK (enteredAmountCents IS NULL OR (typeof(enteredAmountCents) = 'integer' AND enteredAmountCents != 0)),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    prefillAmount INTEGER NOT NULL DEFAULT 1 CHECK (prefillAmount IN (0, 1))
);

CREATE TABLE IF NOT EXISTS sinkingFundPlans (
    id INTEGER PRIMARY KEY,
    templateId INTEGER NOT NULL REFERENCES transactionTemplates(id) ON DELETE RESTRICT,
    frequency TEXT NOT NULL CHECK (frequency IN ('monthly', 'quarterly', 'yearly')),
    expectedDate TEXT NOT NULL CHECK (
        length(expectedDate) = 10
        AND expectedDate GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        AND date(expectedDate, '+0 days') = expectedDate
    ),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE UNIQUE INDEX IF NOT EXISTS oneActiveSinkingPlanPerTemplate
ON sinkingFundPlans(templateId) WHERE active = 1;

CREATE TABLE IF NOT EXISTS flexibleCategoryBudgets (
    id INTEGER PRIMARY KEY,
    categoryId INTEGER NOT NULL REFERENCES categories(id) ON DELETE RESTRICT,
    monthlyTargetCents INTEGER NOT NULL CHECK (typeof(monthlyTargetCents) = 'integer' AND monthlyTargetCents > 0),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE UNIQUE INDEX IF NOT EXISTS oneActiveFlexibleBudgetPerCategory
ON flexibleCategoryBudgets(categoryId) WHERE active = 1;

CREATE TABLE IF NOT EXISTS expectedIncomePlans (
    id INTEGER PRIMARY KEY,
    templateId INTEGER NOT NULL REFERENCES transactionTemplates(id) ON DELETE RESTRICT,
    expectedDate TEXT NOT NULL CHECK (length(expectedDate) = 10 AND date(expectedDate, '+0 days') = expectedDate),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS plannedCreditPayments (
    id INTEGER PRIMARY KEY,
    expectedDate TEXT NOT NULL CHECK (length(expectedDate) = 10 AND date(expectedDate, '+0 days') = expectedDate),
    accountId INTEGER NOT NULL REFERENCES accounts(id) ON DELETE RESTRICT,
    description TEXT NOT NULL CHECK (length(trim(description)) > 0),
    amountCents INTEGER NOT NULL CHECK (typeof(amountCents) = 'integer' AND amountCents > 0),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS simulatorPlans (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    planDate TEXT NOT NULL CHECK (length(planDate) = 10 AND date(planDate, '+0 days') = planDate)
);

CREATE TABLE IF NOT EXISTS simulatorRows (
    id INTEGER PRIMARY KEY,
    planId INTEGER NOT NULL REFERENCES simulatorPlans(id) ON DELETE CASCADE,
    rowType TEXT NOT NULL CHECK (rowType IN ('live', 'income', 'spend', 'transfer', 'buffer')),
    rowOrder INTEGER NOT NULL,
    fromAccountId INTEGER REFERENCES accounts(id) ON DELETE RESTRICT,
    toAccountId INTEGER REFERENCES accounts(id) ON DELETE RESTRICT,
    categoryId INTEGER REFERENCES categories(id) ON DELETE RESTRICT,
    label TEXT,
    amountCents INTEGER CHECK (amountCents IS NULL OR (typeof(amountCents) = 'integer' AND amountCents > 0)),
    amountMode TEXT NOT NULL DEFAULT 'fixed' CHECK (amountMode IN ('fixed', 'payoff')),
    executed INTEGER NOT NULL DEFAULT 0 CHECK (executed IN (0, 1)),
    executedTransactionId INTEGER REFERENCES transactions(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS simulatorRowsPlanIndex ON simulatorRows(planId, rowOrder);

CREATE TRIGGER IF NOT EXISTS simulatorTransactionUnlink
BEFORE DELETE ON transactions
BEGIN
    UPDATE simulatorRows
    SET executed = 0, executedTransactionId = NULL
    WHERE executedTransactionId = OLD.id;
END;

CREATE INDEX IF NOT EXISTS transactionsDateIndex ON transactions(date);
CREATE INDEX IF NOT EXISTS transactionsAccountIndex ON transactions(accountId);
CREATE INDEX IF NOT EXISTS transactionsCategoryIndex ON transactions(categoryId);
CREATE INDEX IF NOT EXISTS transactionsTransferIndex ON transactions(transferId);
"""

testDatabaseGuardEnabled = False


def enableTestDatabaseGuard():
    global testDatabaseGuardEnabled
    testDatabaseGuardEnabled = True


def connectDatabase(databasePath, *, dailyBackups=False):
    """Open a connection with the integrity settings required by the ledger."""
    resolvedDatabasePath = Path(databasePath).resolve()
    productionDatabasePath = (Path(__file__).resolve().parent / "finance.db").resolve()
    if testDatabaseGuardEnabled and resolvedDatabasePath == productionDatabasePath:
        raise RuntimeError("Tests may not open the production finance.db through a writable connection")
    connection = sqlite3.connect(databasePath, factory=LedgerConnection)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    installLedgerContext(connection)
    if dailyBackups:
        connection.dailyBackupDatabase = resolvedDatabasePath
    return connection


def ledgerPreferences(connection):
    requireLedger(connection)
    settings = dict(connection.execute("""SELECT key, value FROM scopedapplicationSettings
        WHERE key IN ('displayCurrency', 'fiscalYearStartMonth', 'locale')""").fetchall())
    currency = settings.get("displayCurrency", ledgerPreferenceDefaults["displayCurrency"])
    locale = settings.get("locale", ledgerPreferenceDefaults["locale"])
    fiscalMonth = settings.get("fiscalYearStartMonth", "1")
    if currency not in ledgerCurrencyOptions:
        currency = ledgerPreferenceDefaults["displayCurrency"]
    if locale not in ledgerLocaleOptions:
        locale = ledgerPreferenceDefaults["locale"]
    return {
        "displayCurrency": currency, "locale": locale,
        "fiscalYearStartMonth": int(fiscalMonth) if isinstance(fiscalMonth, str) and re.fullmatch(r"[1-9]|1[0-2]", fiscalMonth) else 1,
        "currencySymbol": ledgerCurrencyOptions[currency][1],
        "currencyAfterAmount": ledgerLocaleOptions[locale][3],
    }


def saveLedgerPreferences(connection, preferences):
    if not isinstance(preferences, dict) or set(preferences) != set(ledgerPreferenceDefaults):
        raise ValidationError("Submit display currency, fiscal year start month, and locale")
    if not isinstance(preferences["displayCurrency"], str) or preferences["displayCurrency"] not in ledgerCurrencyOptions:
        raise ValidationError("Choose a supported currency", field="displayCurrency")
    if type(preferences["fiscalYearStartMonth"]) is not int or not 1 <= preferences["fiscalYearStartMonth"] <= 12:
        raise ValidationError("Choose a fiscal year start month", field="fiscalYearStartMonth")
    if not isinstance(preferences["locale"], str) or preferences["locale"] not in ledgerLocaleOptions:
        raise ValidationError("Choose a supported locale", field="locale")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        requireOwnerActor(connection)
        previous = ledgerPreferences(connection)
        connection.executemany("""INSERT INTO applicationSettings (key, value) VALUES (?, ?)
            ON CONFLICT(ledgerId, key) DO UPDATE SET value = excluded.value""",
            [(key, str(value)) for key, value in preferences.items() if previous[key] != value])
        return ledgerPreferences(connection)


def formatLedgerNumber(hundredths, preferences=None, *, grouped=True):
    locale = preferences["locale"] if preferences else "en-US"
    _, separator, decimal, _ = ledgerLocaleOptions[locale]
    whole, fraction = divmod(abs(hundredths), 100)
    digits = f"{whole:,}".replace(",", separator) if grouped else str(whole)
    return f"{'-' if hundredths < 0 else ''}{digits}{decimal}{fraction:02d}"


def formatLedgerMoney(cents, preferences=None):
    if cents is None:
        return "—"
    number = formatLedgerNumber(abs(cents), preferences)
    sign = "-" if cents < 0 else ""
    symbol = preferences["currencySymbol"] if preferences else "$"
    if preferences and preferences["currencyAfterAmount"]:
        return f"{sign}{number}\u00a0{symbol.strip()}"
    return f"{sign}{symbol}{number}"


def localTimestamp(timestamp, includeOffset=False):
    if not timestamp:
        return "Not recorded"
    localTime = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone()
    pattern = "%Y-%m-%d %H:%M:%S %Z" + (" (UTC%z)" if includeOffset else "")
    return localTime.strftime(pattern)


def hasTable(connection, table):
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


def initializeDatabase(databasePath):
    """Create or upgrade the schema without changing user-owned configuration."""
    databasePath = Path(databasePath)
    databasePath.parent.mkdir(parents=True, exist_ok=True)

    connection = connectDatabase(databasePath)
    backupPath = None
    try:
        currentVersion = connection.execute("PRAGMA user_version").fetchone()[0]
        hasSchema = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'accounts'"
        ).fetchone()
        if currentVersion > schemaVersion:
            raise RuntimeError(
                f"Database schema version {currentVersion} is newer than supported version {schemaVersion}"
            )
        # Earlier 26.11 recovery copies can lack the optional login storage.
        needsSessionSchema = hasSchema and currentVersion == 31 and not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'browserSessions'"
        ).fetchone()
        # An early 26.12 draft used 32 for daily-backup tracking alone.
        needsVersion32 = schemaVersion >= 32 and (
            currentVersion < 32 or (currentVersion in (32, 33) and version32SchemaNeedsCompletion(connection))
        )
        needsVersion33 = schemaVersion >= 33 and (currentVersion < 33 or needsVersion32 or version33SchemaNeedsCompletion(connection))
        needsBrowserIds = schemaVersion >= 33 and (needsVersion33 or not hasTable(connection, "browserRecordIds"))
        needsUuidKeys = schemaVersion >= 33 and (not hasSchema or any(
            not recordUsesUuids(connection, table) for table in uuidKeyTables
        ))
        simulatorColumns = {row["name"] for row in connection.execute("PRAGMA table_info(simulatorRows)")}
        needsSimulatorTemplateSelection = schemaVersion >= 33 and "selectedTemplateId" not in simulatorColumns
        needsSimulatorGoalAllocation = schemaVersion >= 33 and "executedAllocationCents" not in simulatorColumns
        if hasSchema and (currentVersion < schemaVersion or needsSessionSchema or needsVersion32 or needsVersion33
                          or needsBrowserIds or needsUuidKeys or needsSimulatorTemplateSelection or needsSimulatorGoalAllocation):
            integrityResult = connection.execute("PRAGMA integrity_check").fetchone()[0]
            if integrityResult != "ok":
                raise RuntimeError(f"Pre-migration database integrity check failed: {integrityResult}")
            backupsDirectory = databasePath.parent / "backups"
            backupsDirectory.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            candidateBackupPath = backupsDirectory / f"pre-migration-v{currentVersion}-to-v{schemaVersion}-{timestamp}.db"
            try:
                with closing(sqlite3.connect(candidateBackupPath)) as backupConnection:
                    connection.backup(backupConnection)
                    clearBrowserSessionsFromBackup(backupConnection)
                    backupIntegrity = backupConnection.execute("PRAGMA integrity_check").fetchall()
                    backupVersion = backupConnection.execute("PRAGMA user_version").fetchone()[0]
                    backupHasSchema = backupConnection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'accounts'"
                    ).fetchone()
                    if backupIntegrity != [("ok",)] or backupVersion != currentVersion or not backupHasSchema:
                        raise RuntimeError("Pre-migration backup verification failed")
            except Exception:
                logging.exception("Pre-migration backup creation or verification failed: %s", candidateBackupPath)
                raise
            # Only a completed, verified snapshot may ever replace the source database.
            backupPath = candidateBackupPath
            logging.info(
                "Upgrading database schema from %s to %s; backup: %s",
                currentVersion, schemaVersion, backupPath,
            )
        if currentVersion < 3 and connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'accounts'"
        ).fetchone():
            migrateToVersion3(connection)
        if currentVersion < 4 and connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'transactionTemplates'"
        ).fetchone():
            migrateToVersion4(connection)
        if currentVersion < 5 and hasSchema:
            migrateToVersion5(connection)
        if currentVersion < 6 and hasSchema:
            migrateToVersion6(connection)
        if currentVersion < 7 and hasSchema:
            migrateToVersion7(connection)
        if currentVersion < 8 and hasSchema:
            migrateToVersion8(connection)
        if currentVersion < 9 and hasSchema:
            migrateToVersion9(connection)
        if currentVersion < 10 and hasSchema:
            migrateToVersion10(connection)
        if currentVersion < 11 and hasSchema:
            migrateToVersion11(connection)
        if currentVersion < 12 and hasSchema:
            migrateToVersion12(connection)
        if currentVersion < 13 and hasSchema:
            migrateToVersion13(connection)
        if currentVersion < 14 and hasSchema:
            migrateToVersion14(connection)
        if currentVersion < 15 and hasSchema:
            migrateToVersion15(connection)
        if currentVersion < 16 and hasSchema:
            migrateToVersion16(connection)
        if currentVersion < 17 and hasSchema:
            migrateToVersion17(connection)
        if currentVersion < 18 and hasSchema:
            migrateToVersion18(connection)
        if currentVersion < 19:
            migrateToVersion19(connection)
        if currentVersion < 20:
            migrateToVersion20(connection)
        connection.executescript(schemaSql)
        if currentVersion < 21:
            migrateToVersion21(connection)
        accountColumns = {
            row["name"] for row in connection.execute("PRAGMA table_info(accounts)")
        }
        if "balanceOffsetCents" not in accountColumns:
            connection.execute(
                "ALTER TABLE accounts ADD COLUMN balanceOffsetCents INTEGER NOT NULL DEFAULT 0"
            )
        if currentVersion < 22:
            if not hasSchema:
                createExternalSystemAccount(connection)
            validateExternalSystemAccount(connection)
            migrateToVersion22(connection)
        if currentVersion < 23:
            migrateToVersion23(connection)
        if currentVersion < 24:
            migrateToVersion24(connection)
        if currentVersion < 25:
            migrateToVersion25(connection)
        if currentVersion < 26:
            migrateToVersion26(connection)
        if currentVersion < 27:
            migrateToVersion27(connection)
        if currentVersion < 28 <= schemaVersion:
            migrateToVersion28(connection)
        if currentVersion < 29 <= schemaVersion:
            from push import migratePush
            migratePush(connection)
        if currentVersion < 30 <= schemaVersion:
            from cliDeletion import migration
            migration(connection)
        if currentVersion < 31 <= schemaVersion:
            migrateToVersion31(connection)
        elif needsSessionSchema:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                migrateBrowserSessions(connection)
        if needsVersion32:
            migrateToVersion32(connection, recordVersion=currentVersion < 33)
            installLedgerContext(connection)
        if needsVersion33:
            migrateToVersion33(connection)
            installLedgerContext(connection)
        elif needsBrowserIds:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                installBrowserRecordIds(connection)
        if needsUuidKeys:
            migrateUuidKeys(connection)
            installLedgerContext(connection)
        if needsSimulatorTemplateSelection or needsSimulatorGoalAllocation:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                if needsSimulatorTemplateSelection:
                    connection.execute("""ALTER TABLE simulatorRows ADD COLUMN selectedTemplateId TEXT
                        REFERENCES transactionTemplates(id) ON DELETE SET NULL""")
                if needsSimulatorGoalAllocation:
                    addSimulatorGoalAllocation(connection)
            installLedgerContext(connection)
        connection.commit()
        foreignKeyFailure = connection.execute("PRAGMA foreign_key_check").fetchone()
        integrityResult = connection.execute("PRAGMA integrity_check").fetchone()[0]
        finalVersion = connection.execute("PRAGMA user_version").fetchone()[0]
        if foreignKeyFailure or integrityResult != "ok" or finalVersion != schemaVersion:
            raise RuntimeError("Database migration verification failed")
    except Exception as upgradeError:
        connection.rollback()
        if backupPath is not None:
            try:
                restoreUri = f"{backupPath.resolve().as_uri()}?mode=ro"
                with closing(sqlite3.connect(restoreUri, uri=True)) as restoreConnection:
                    restoreConnection.backup(connection)
                    connection.commit()
            except Exception as recoveryError:
                logging.exception("Database upgrade failed (%s); recovery also failed; verified backup retained: %s", upgradeError, backupPath)
                raise RuntimeError(
                    f"Database upgrade failed: {upgradeError}; recovery failed: {recoveryError}; "
                    f"verified backup retained at {backupPath}"
                ) from upgradeError
            logging.error("Database upgrade failed (%s); original database restored; verified backup retained: %s", upgradeError, backupPath)
        raise
    finally:
        connection.close()


def migrateToVersion3(connection):
    """Add transaction pins and descriptive credit subtypes without touching ledger data."""
    transactionColumns = {
        row["name"] for row in connection.execute("PRAGMA table_info(transactions)")
    }
    if "pinned" not in transactionColumns:
        connection.execute(
            "ALTER TABLE transactions ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1))"
        )

    accountSql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'accounts'"
    ).fetchone()["sql"]
    if "Personal Loan" not in accountSql:
        connection.commit()
        connection.execute("PRAGMA foreign_keys = OFF")
        try:
            connection.executescript(
                """
                CREATE TABLE accountsVersion3 (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
                    accountClass TEXT NOT NULL CHECK (accountClass IN ('cash', 'credit')),
                    accountSubtype TEXT CHECK (
                        (accountClass = 'cash' AND (accountSubtype IS NULL OR accountSubtype IN ('checking', 'savings', 'other')))
                        OR (accountClass = 'credit' AND (accountSubtype IS NULL OR accountSubtype IN ('Credit Card', 'Personal Loan', 'Other')))
                    ),
                    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                    displayOrder INTEGER NOT NULL DEFAULT 0,
                    balanceOffsetCents INTEGER NOT NULL DEFAULT 0 CHECK (typeof(balanceOffsetCents) = 'integer')
                );
                INSERT INTO accountsVersion3
                    (id, name, accountClass, accountSubtype, active, displayOrder, balanceOffsetCents)
                SELECT id, name, accountClass,
                       CASE WHEN accountClass = 'credit' AND accountSubtype IS NULL
                            THEN 'Credit Card' ELSE accountSubtype END,
                       active, displayOrder, balanceOffsetCents
                FROM accounts;
                DROP TABLE accounts;
                ALTER TABLE accountsVersion3 RENAME TO accounts;
                """
            )
        finally:
            connection.execute("PRAGMA foreign_keys = ON")
        if connection.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("Version 3 migration created a foreign key violation")


def migrateToVersion4(connection):
    """Allow partial templates while preserving every existing preset."""
    connection.executescript(
        """
        CREATE TABLE transactionTemplatesVersion4 (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
            accountId INTEGER REFERENCES accounts(id) ON DELETE RESTRICT,
            description TEXT CHECK (description IS NULL OR length(trim(description)) > 0),
            categoryId INTEGER REFERENCES categories(id) ON DELETE RESTRICT,
            enteredAmountCents INTEGER CHECK (enteredAmountCents IS NULL OR (typeof(enteredAmountCents) = 'integer' AND enteredAmountCents != 0)),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            displayOrder INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO transactionTemplatesVersion4
            (id, name, accountId, description, categoryId, enteredAmountCents, active, displayOrder)
        SELECT id, name, accountId, description, categoryId, enteredAmountCents, active, displayOrder
        FROM transactionTemplates;
        DROP TABLE transactionTemplates;
        ALTER TABLE transactionTemplatesVersion4 RENAME TO transactionTemplates;
        """
    )


def migrateToVersion5(connection):
    """Add configurable reimbursement shortcuts and optional credit limits."""
    accountColumns = {row["name"] for row in connection.execute("PRAGMA table_info(accounts)")}
    if "creditLimitCents" not in accountColumns:
        connection.execute(
            "ALTER TABLE accounts ADD COLUMN creditLimitCents INTEGER CHECK (creditLimitCents IS NULL OR (typeof(creditLimitCents) = 'integer' AND creditLimitCents > 0))"
        )
    categoryColumns = {row["name"] for row in connection.execute("PRAGMA table_info(categories)")}
    if "offerReimbursement" not in categoryColumns:
        connection.execute(
            "ALTER TABLE categories ADD COLUMN offerReimbursement INTEGER NOT NULL DEFAULT 0 CHECK (offerReimbursement IN (0, 1))"
        )
        connection.execute(
            "UPDATE categories SET offerReimbursement = 1 WHERE name = ?", ("Pass-Through",)
        )


def migrateToVersion16(connection):
    """Add optional Cash minimum guardrails without changing ledger data."""
    accountColumns = {row["name"] for row in connection.execute("PRAGMA table_info(accounts)")}
    if "minimumBalanceCents" not in accountColumns:
        connection.execute("ALTER TABLE accounts ADD COLUMN minimumBalanceCents INTEGER CHECK (minimumBalanceCents IS NULL OR (typeof(minimumBalanceCents) = 'integer' AND minimumBalanceCents > 0))")
    if "minimumCautionPercent" not in accountColumns:
        connection.execute("ALTER TABLE accounts ADD COLUMN minimumCautionPercent INTEGER CHECK (minimumCautionPercent IS NULL OR (typeof(minimumCautionPercent) = 'integer' AND minimumCautionPercent >= 0))")


def migrateToVersion17(connection):
    """Add optional per-card utilization warnings without changing financial data."""
    accountColumns = {row["name"] for row in connection.execute("PRAGMA table_info(accounts)")}
    if "utilizationWarningBasisPoints" not in accountColumns:
        connection.execute(
            "ALTER TABLE accounts ADD COLUMN utilizationWarningBasisPoints INTEGER "
            "CHECK (utilizationWarningBasisPoints IS NULL OR (typeof(utilizationWarningBasisPoints) = 'integer' "
            "AND utilizationWarningBasisPoints BETWEEN 1 AND 10000))"
        )


def createExternalSystemAccount(connection):
    if connection.execute("PRAGMA user_version").fetchone()[0] >= 22:
        requireLedger(connection)
    connection.execute(
        "INSERT INTO accounts (name, accountClass, systemIdentity) VALUES ('External', 'system', 'external')"
    )


def validateExternalSystemAccount(connection):
    if connection.execute("PRAGMA user_version").fetchone()[0] >= 22:
        requireLedger(connection)
        table = "scopedaccounts"
    else:
        table = "accounts"
    external = connection.execute(
        f"SELECT id FROM {table} WHERE systemIdentity = 'external' AND accountClass = 'system' AND name = 'External' AND active = 1"
    ).fetchone()
    if not external:
        raise RuntimeError("Required External System Account is missing or invalid; restore a backup or contact support")


def migrateToVersion18(connection):
    """Add the immutable External transfer boundary without altering ledger rows."""
    accountColumns = {row["name"] for row in connection.execute("PRAGMA table_info(accounts)")}
    conflicting = connection.execute(
        "SELECT name FROM accounts WHERE lower(name) = 'external' AND accountClass != 'system'"
    ).fetchone()
    if conflicting:
        raise RuntimeError("Rename the existing user-owned account named External before upgrading")
    existingExternalSystem = "systemIdentity" in accountColumns and connection.execute(
        "SELECT 1 FROM accounts WHERE systemIdentity = 'external' AND accountClass = 'system'"
    ).fetchone()
    connection.commit()
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        connection.executescript("""
            CREATE TABLE accountsVersion18 (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
                accountClass TEXT NOT NULL CHECK (accountClass IN ('cash', 'credit', 'system')),
                accountSubtype TEXT CHECK (
                    (accountClass = 'cash' AND (accountSubtype IS NULL OR accountSubtype IN ('checking', 'savings', 'other')))
                    OR (accountClass = 'credit' AND (accountSubtype IS NULL OR accountSubtype IN ('Credit Card', 'Personal Loan', 'Other')))
                    OR (accountClass = 'system' AND accountSubtype IS NULL)
                ),
                active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                displayOrder INTEGER NOT NULL DEFAULT 0,
                balanceOffsetCents INTEGER NOT NULL DEFAULT 0 CHECK (typeof(balanceOffsetCents) = 'integer'),
                creditLimitCents INTEGER CHECK (creditLimitCents IS NULL OR (typeof(creditLimitCents) = 'integer' AND creditLimitCents > 0)),
                minimumBalanceCents INTEGER CHECK (minimumBalanceCents IS NULL OR (typeof(minimumBalanceCents) = 'integer' AND minimumBalanceCents > 0)),
                minimumCautionPercent INTEGER CHECK (minimumCautionPercent IS NULL OR (typeof(minimumCautionPercent) = 'integer' AND minimumCautionPercent >= 0)),
                utilizationWarningBasisPoints INTEGER CHECK (utilizationWarningBasisPoints IS NULL OR (typeof(utilizationWarningBasisPoints) = 'integer' AND utilizationWarningBasisPoints BETWEEN 1 AND 10000)),
                systemIdentity TEXT UNIQUE CHECK (systemIdentity IS NULL OR systemIdentity = 'external'),
                CHECK (accountClass != 'system' OR (systemIdentity = 'external' AND name = 'External' AND active = 1 AND balanceOffsetCents = 0 AND creditLimitCents IS NULL AND minimumBalanceCents IS NULL AND minimumCautionPercent IS NULL AND utilizationWarningBasisPoints IS NULL))
            );
            INSERT INTO accountsVersion18 (id,name,accountClass,accountSubtype,active,displayOrder,balanceOffsetCents,creditLimitCents,minimumBalanceCents,minimumCautionPercent,utilizationWarningBasisPoints,systemIdentity)
            SELECT id,name,accountClass,accountSubtype,active,displayOrder,balanceOffsetCents,creditLimitCents,minimumBalanceCents,minimumCautionPercent,utilizationWarningBasisPoints,
                   CASE WHEN accountClass = 'system' THEN 'external' ELSE NULL END FROM accounts;
            DROP TABLE accounts;
            ALTER TABLE accountsVersion18 RENAME TO accounts;
        """)
        if not existingExternalSystem:
            createExternalSystemAccount(connection)
    finally:
        connection.execute("PRAGMA foreign_keys = ON")
    if connection.execute("PRAGMA foreign_key_check").fetchone():
        raise sqlite3.IntegrityError("Version 18 migration created a foreign key violation")


def migrateToVersion6(connection):
    """Make category financial meaning explicit while preserving historical outcomes."""
    categoryColumns = {row["name"] for row in connection.execute("PRAGMA table_info(categories)")}
    if "reportingRole" not in categoryColumns:
        connection.execute("ALTER TABLE categories ADD COLUMN reportingRole TEXT NOT NULL DEFAULT 'expense' CHECK (reportingRole IN ('expense', 'income'))")
    incomeCategory = connection.execute("SELECT id FROM categories WHERE name = ?", ("Income/Reimbursement",)).fetchone()
    if incomeCategory:
        connection.execute("UPDATE categories SET reportingRole = 'income' WHERE id = ?", (incomeCategory["id"],))
    connection.execute("CREATE TABLE IF NOT EXISTS applicationSettings (key TEXT PRIMARY KEY, value TEXT)")
    if incomeCategory:
        connection.execute("INSERT OR IGNORE INTO applicationSettings (key, value) VALUES ('reimbursementCategoryId', ?)", (str(incomeCategory["id"]),))


def migrateToVersion7(connection):
    """Add informational sinking-fund plans without changing the ledger."""
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS sinkingFundPlans (
            id INTEGER PRIMARY KEY,
            templateId INTEGER NOT NULL REFERENCES transactionTemplates(id) ON DELETE RESTRICT,
            frequency TEXT NOT NULL CHECK (frequency IN ('quarterly', 'yearly')),
            expectedDate TEXT NOT NULL CHECK (
                length(expectedDate) = 10
                AND expectedDate GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                AND date(expectedDate, '+0 days') = expectedDate
            ),
            displayOrder INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
        );
        CREATE UNIQUE INDEX IF NOT EXISTS oneActiveSinkingPlanPerTemplate
        ON sinkingFundPlans(templateId) WHERE active = 1;
        """
    )


def migrateToVersion8(connection):
    """Remove manual Sinking Fund ordering while preserving schedule anchors."""
    connection.executescript(
        """
        CREATE TABLE sinkingFundPlansVersion8 (
            id INTEGER PRIMARY KEY,
            templateId INTEGER NOT NULL REFERENCES transactionTemplates(id) ON DELETE RESTRICT,
            frequency TEXT NOT NULL CHECK (frequency IN ('quarterly', 'yearly')),
            expectedDate TEXT NOT NULL CHECK (
                length(expectedDate) = 10
                AND expectedDate GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                AND date(expectedDate, '+0 days') = expectedDate
            ),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
        );
        INSERT INTO sinkingFundPlansVersion8
            (id, templateId, frequency, expectedDate, active)
        SELECT id, templateId, frequency, expectedDate, active
        FROM sinkingFundPlans;
        DROP TABLE sinkingFundPlans;
        ALTER TABLE sinkingFundPlansVersion8 RENAME TO sinkingFundPlans;
        CREATE UNIQUE INDEX oneActiveSinkingPlanPerTemplate
        ON sinkingFundPlans(templateId) WHERE active = 1;
        """
    )


def migrateToVersion9(connection):
    """Allow Monthly recurring plans while preserving every existing Budget plan."""
    connection.executescript(
        """
        CREATE TABLE sinkingFundPlansVersion9 (
            id INTEGER PRIMARY KEY,
            templateId INTEGER NOT NULL REFERENCES transactionTemplates(id) ON DELETE RESTRICT,
            frequency TEXT NOT NULL CHECK (frequency IN ('monthly', 'quarterly', 'yearly')),
            expectedDate TEXT NOT NULL CHECK (
                length(expectedDate) = 10
                AND expectedDate GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                AND date(expectedDate, '+0 days') = expectedDate
            ),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
        );
        INSERT INTO sinkingFundPlansVersion9
            (id, templateId, frequency, expectedDate, active)
        SELECT id, templateId, frequency, expectedDate, active
        FROM sinkingFundPlans;
        DROP TABLE sinkingFundPlans;
        ALTER TABLE sinkingFundPlansVersion9 RENAME TO sinkingFundPlans;
        CREATE UNIQUE INDEX oneActiveSinkingPlanPerTemplate
        ON sinkingFundPlans(templateId) WHERE active = 1;
        """
    )


def migrateToVersion10(connection):
    """Add informational flexible monthly planning without changing the ledger."""
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS flexibleCategoryBudgets (
            id INTEGER PRIMARY KEY,
            categoryId INTEGER NOT NULL REFERENCES categories(id) ON DELETE RESTRICT,
            monthlyTargetCents INTEGER NOT NULL CHECK (typeof(monthlyTargetCents) = 'integer' AND monthlyTargetCents > 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
        );
        CREATE UNIQUE INDEX IF NOT EXISTS oneActiveFlexibleBudgetPerCategory
        ON flexibleCategoryBudgets(categoryId) WHERE active = 1;
        CREATE TABLE IF NOT EXISTS expectedIncomePlans (
            id INTEGER PRIMARY KEY,
            templateId INTEGER NOT NULL REFERENCES transactionTemplates(id) ON DELETE RESTRICT,
            expectedDate TEXT NOT NULL CHECK (length(expectedDate) = 10 AND date(expectedDate, '+0 days') = expectedDate),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
        );
        CREATE TABLE IF NOT EXISTS plannedCreditPayments (
            id INTEGER PRIMARY KEY,
            expectedDate TEXT NOT NULL CHECK (length(expectedDate) = 10 AND date(expectedDate, '+0 days') = expectedDate),
            accountId INTEGER NOT NULL REFERENCES accounts(id) ON DELETE RESTRICT,
            description TEXT NOT NULL CHECK (length(trim(description)) > 0),
            amountCents INTEGER NOT NULL CHECK (typeof(amountCents) = 'integer' AND amountCents > 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
        );
        """
    )


def migrateToVersion11(connection):
    """Add the transaction-entry amount-prefill preference to existing templates."""
    templateColumns = {row["name"] for row in connection.execute("PRAGMA table_info(transactionTemplates)")}
    if "prefillAmount" not in templateColumns:
        connection.execute(
            "ALTER TABLE transactionTemplates ADD COLUMN prefillAmount INTEGER NOT NULL DEFAULT 1 CHECK (prefillAmount IN (0, 1))"
        )


def migrateToVersion12(connection):
    """Add independent, configuration-only Money Simulator plans and rows."""
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS simulatorPlans (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            planDate TEXT NOT NULL CHECK (length(planDate) = 10 AND date(planDate, '+0 days') = planDate)
        );
        CREATE TABLE IF NOT EXISTS simulatorRows (
            id INTEGER PRIMARY KEY,
            planId INTEGER NOT NULL REFERENCES simulatorPlans(id) ON DELETE CASCADE,
            rowType TEXT NOT NULL CHECK (rowType IN ('live', 'income', 'spend', 'transfer')),
            rowOrder INTEGER NOT NULL,
            fromAccountId INTEGER REFERENCES accounts(id) ON DELETE RESTRICT,
            toAccountId INTEGER REFERENCES accounts(id) ON DELETE RESTRICT,
            categoryId INTEGER REFERENCES categories(id) ON DELETE RESTRICT,
            label TEXT,
            amountCents INTEGER CHECK (amountCents IS NULL OR (typeof(amountCents) = 'integer' AND amountCents > 0)),
            amountMode TEXT NOT NULL DEFAULT 'fixed' CHECK (amountMode IN ('fixed', 'payoff'))
        );
        CREATE INDEX IF NOT EXISTS simulatorRowsPlanIndex ON simulatorRows(planId, rowOrder);
    """)


def migrateToVersion13(connection):
    """Add an explicit derived payoff amount mode without changing existing rows."""
    rowColumns = {row["name"] for row in connection.execute("PRAGMA table_info(simulatorRows)")}
    if "amountMode" not in rowColumns:
        connection.execute(
            "ALTER TABLE simulatorRows ADD COLUMN amountMode TEXT NOT NULL DEFAULT 'fixed' "
            "CHECK (amountMode IN ('fixed', 'payoff'))"
        )


def migrateToVersion14(connection):
    """Add one-way Simulator execution state and canonical ledger-row links."""
    rowColumns = {row["name"] for row in connection.execute("PRAGMA table_info(simulatorRows)")}
    if "executed" not in rowColumns:
        connection.execute(
            "ALTER TABLE simulatorRows ADD COLUMN executed INTEGER NOT NULL DEFAULT 0 "
            "CHECK (executed IN (0, 1))"
        )
    if "executedTransactionId" not in rowColumns:
        connection.execute(
            "ALTER TABLE simulatorRows ADD COLUMN executedTransactionId INTEGER "
            "REFERENCES transactions(id) ON DELETE SET NULL"
        )
    connection.execute(
        """CREATE TRIGGER IF NOT EXISTS simulatorTransactionUnlink
           BEFORE DELETE ON transactions BEGIN
               UPDATE simulatorRows SET executed=0, executedTransactionId=NULL
               WHERE executedTransactionId=OLD.id;
           END"""
    )


def migrateToVersion15(connection):
    """Allow planning-only Buffer rows without adding ledger state."""
    connection.executescript("""
        DROP TRIGGER IF EXISTS simulatorTransactionUnlink;
        DROP INDEX IF EXISTS simulatorRowsPlanIndex;
        ALTER TABLE simulatorRows RENAME TO simulatorRowsVersion14;
        CREATE TABLE simulatorRows (
            id INTEGER PRIMARY KEY,
            planId INTEGER NOT NULL REFERENCES simulatorPlans(id) ON DELETE CASCADE,
            rowType TEXT NOT NULL CHECK (rowType IN ('live', 'income', 'spend', 'transfer', 'buffer')),
            rowOrder INTEGER NOT NULL,
            fromAccountId INTEGER REFERENCES accounts(id) ON DELETE RESTRICT,
            toAccountId INTEGER REFERENCES accounts(id) ON DELETE RESTRICT,
            categoryId INTEGER REFERENCES categories(id) ON DELETE RESTRICT,
            label TEXT,
            amountCents INTEGER CHECK (amountCents IS NULL OR (typeof(amountCents) = 'integer' AND amountCents > 0)),
            amountMode TEXT NOT NULL DEFAULT 'fixed' CHECK (amountMode IN ('fixed', 'payoff')),
            executed INTEGER NOT NULL DEFAULT 0 CHECK (executed IN (0, 1)),
            executedTransactionId INTEGER REFERENCES transactions(id) ON DELETE SET NULL
        );
        INSERT INTO simulatorRows
            (id, planId, rowType, rowOrder, fromAccountId, toAccountId, categoryId,
             label, amountCents, amountMode, executed, executedTransactionId)
        SELECT id, planId, rowType, rowOrder, fromAccountId, toAccountId, categoryId,
               label, amountCents, amountMode, executed, executedTransactionId
        FROM simulatorRowsVersion14;
        DROP TABLE simulatorRowsVersion14;
        CREATE INDEX simulatorRowsPlanIndex ON simulatorRows(planId, rowOrder);
        CREATE TRIGGER simulatorTransactionUnlink
        BEFORE DELETE ON transactions
        BEGIN
            UPDATE simulatorRows
            SET executed = 0, executedTransactionId = NULL
            WHERE executedTransactionId = OLD.id;
        END;
    """)


def parseUsdTermCents(amountText, allowSign=True):
    """Parse one strict USD term to cents; expression arithmetic happens separately."""
    signPattern = r"[+-]?" if allowSign else ""
    if re.fullmatch(rf"{signPattern}\$?(?:\d+\.\d{{3,}}|\.\d{{3,}})", amountText):
        raise ValidationError("Amount must have no more than two decimal places")
    match = re.fullmatch(
        rf"(?P<sign>{signPattern})(?:\$)?(?P<whole>(?:0|[1-9]\d*)|(?:[1-9]\d{{0,2}}(?:,\d{{3}})+))?(?:\.(?P<fraction>\d{{1,2}}))?",
        amountText,
    )
    if not match or (match.group("whole") is None and match.group("fraction") is None):
        raise ValidationError("Amount: use a value like 12.50.")
    wholeCents = int((match.group("whole") or "0").replace(",", "")) * 100
    fraction = (match.group("fraction") or "").ljust(2, "0")
    amountCents = wholeCents + int(fraction or "0")
    return -amountCents if match.group("sign") == "-" else amountCents


def parseMoneyExpressionCents(rawAmount):
    """Evaluate the deliberately tiny USD addition/subtraction grammar in integer cents."""
    if isinstance(rawAmount, bool) or rawAmount is None:
        raise ValidationError("Amount is required")
    amountText = str(rawAmount).strip()
    if not amountText:
        raise ValidationError("Amount is required")
    if len(amountText) > 200:
        raise ValidationError("Amount expression is too long")
    firstSignLength = 1 if amountText[0] in "+-" else 0
    terms = re.split(r"\s*([+-])\s*", amountText[firstSignLength:])
    if firstSignLength:
        terms[0] = amountText[0] + terms[0]
    if len(terms) > 99:
        raise ValidationError("Amount expression has too many terms")
    amountCents = parseUsdTermCents(terms[0], allowSign=True)
    for index in range(1, len(terms), 2):
        operator, termText = terms[index], terms[index + 1]
        termCents = parseUsdTermCents(termText, allowSign=False)
        amountCents = amountCents + termCents if operator == "+" else amountCents - termCents
    if abs(amountCents) > 9223372036854775807:
        raise ValidationError("Amount is too large")
    return amountCents


def parseMoneyCents(rawAmount, positiveOnly=False, *, field=None, label="Amount"):
    """Parse a strict USD value or limited addition/subtraction expression to cents."""
    try:
        amountCents = parseMoneyExpressionCents(rawAmount)
        if positiveOnly and amountCents <= 0:
            raise ValidationError("Amount must be greater than zero")
    except ValidationError as error:
        if not field:
            raise
        message = str(error)
        if label != "Amount":
            message = label + message.removeprefix("Amount")
        raise ValidationError(message, field=field) from error
    return amountCents


def validateDate(rawDate, *, field=None, label="Date"):
    message = f"Enter a valid {label.lower()}." if field else "Date must use YYYY-MM-DD"
    try:
        parsedDate = datetime.strptime(str(rawDate), "%Y-%m-%d").date()
    except ValueError as error:
        raise ValidationError(message, field=field) from error
    if parsedDate.isoformat() != rawDate:
        raise ValidationError(message, field=field)
    return rawDate


def requireText(rawText, fieldName, *, field=None):
    textValue = str(rawText or "").strip()
    if not textValue:
        raise ValidationError(f"{fieldName} is required", field=field)
    return textValue


def accountBalances(connection, activeOnly=False, accountIds=None):
    requireLedger(connection)
    accountFilters = []
    filterValues = []
    if activeOnly:
        accountFilters.append("a.active = 1")
    if accountIds is not None:
        if not accountIds:
            return []
        accountFilters.append("a.id IN (" + ", ".join("?" for accountId in accountIds) + ")")
        filterValues.extend(accountIds)
    whereClause = "WHERE " + " AND ".join(accountFilters) if accountFilters else ""
    return connection.execute(
        f"""
        SELECT a.*, a.balanceOffsetCents + COALESCE(SUM(t.amountCents), 0) AS balanceCents
        FROM scopedaccounts AS a
        LEFT JOIN scopedtransactions AS t ON t.accountId = a.id
        {whereClause}
        GROUP BY a.id
        ORDER BY CASE a.accountClass WHEN 'cash' THEN 0 WHEN 'credit' THEN 1 ELSE 2 END,
                 LOWER(a.name), a.id
        """,
        filterValues,
    ).fetchall()


uuidPattern = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def isRecordUuid(value):
    return type(value) is str and uuidPattern.fullmatch(value) is not None


uuidKeyTables = frozenset({
    "accounts", "categories", "transactions", "transactionTemplates", "sinkingFundPlans",
    "flexibleCategoryBudgets", "expectedIncomePlans", "plannedCreditPayments", "simulatorPlans",
    "simulatorRows", "savingsGoals", "pendingSubmissions", "integrationSecrets", "users",
    "auditEvents", "userEvents", "sharingInvitations", "ownershipTransfers", "pushSubscriptions",
    "dailyBackupState", "pushConfiguration",
})


def recordUsesUuids(connection, table):
    return any(row["name"] == "id" and row["type"] == "TEXT"
               for row in connection.execute("SELECT name, type FROM pragma_table_info(?)", (table,)))


def recordIdentifier(connection, table, value, errorMessage, *, optional=False):
    if optional and value in (None, ""):
        return None
    if isRecordUuid(value):
        return value
    if not recordUsesUuids(connection, table):
        return integerFieldValue(value, errorMessage, optional=optional)
    raise ValidationError(errorMessage)


def accountIdentifier(connection, value, errorMessage="Account ID must be a UUID", *, optional=False):
    return recordIdentifier(connection, "accounts", value, errorMessage, optional=optional)


def categoryIdentifier(connection, value, errorMessage="Category ID must be a UUID", *, optional=False):
    return recordIdentifier(connection, "categories", value, errorMessage, optional=optional)


def integerFieldValue(rawValue, errorMessage, optional=False):
    if optional and rawValue in (None, ""):
        return None
    if type(rawValue) not in (int, str):
        raise ValidationError(errorMessage)
    if isinstance(rawValue, str) and not re.fullmatch(r"[+-]?[0-9]+", rawValue.strip()):
        raise ValidationError(errorMessage)
    try:
        integerValue = int(rawValue)
    except ValueError as error:
        raise ValidationError(errorMessage) from error
    if not -9223372036854775808 <= integerValue <= 9223372036854775807:
        raise ValidationError(errorMessage)
    return integerValue


def getAccount(connection, accountId, activeRequired=False, *, field="accountId", label="Account"):
    requireLedger(connection)
    if accountId in (None, ""):
        raise ValidationError("Choose an account." if label == "Account" else f"{label} is required.", field=field)
    try:
        accountId = accountIdentifier(connection, accountId, f"{label} is unavailable.")
    except ValidationError as error:
        raise ValidationError(str(error), field=field) from error
    account = connection.execute(
        "SELECT * FROM scopedaccounts WHERE id = ?", (accountId,)
    ).fetchone()
    if not account:
        raise ValidationError(f"{label} is unavailable.", field=field)
    if activeRequired and not account["active"]:
        raise ValidationError(f"{label} is archived", field=field)
    return account


def categoryWithChildrenFlag(connection, categoryId):
    requireLedger(connection)
    categoryId = categoryIdentifier(connection, categoryId, optional=True)
    return connection.execute(
        """SELECT c.*, EXISTS(SELECT 1 FROM scopedcategories child WHERE child.parentCategoryId = c.id) AS hasChildren
           FROM scopedcategories c WHERE c.id = ?""", (categoryId,)
    ).fetchone()


def getSelectableCategory(connection, categoryId, allowArchived=False):
    category = categoryWithChildrenFlag(connection, categoryId)
    if not category:
        raise ValidationError("Category is unavailable.", field="categoryId")
    if not allowArchived and not category["active"]:
        raise ValidationError("Category is archived", field="categoryId")
    if category["hasChildren"]:
        raise ValidationError("Rollup categories cannot receive transactions", field="categoryId")
    return category


def storedAmountForCategory(reportingRole, enteredAmountCents):
    if reportingRole == "income":
        return enteredAmountCents
    return -enteredAmountCents


def prepareTransaction(connection, accountId, transactionDate, description, categoryId, enteredAmount, pinned=False, *, reimbursement=False):
    requireLedger(connection)
    prefix = "Reimbursement " if reimbursement else ""
    fieldPrefix = "reimbursement." if reimbursement else ""
    validateDate(transactionDate, field=f"{fieldPrefix}date", label=f"{prefix}Date")
    description = requireText(description, f"{prefix}Description", field=f"{fieldPrefix}description")
    account = getAccount(connection, accountId, activeRequired=True, field=f"{fieldPrefix}accountId", label=f"{prefix}Account")
    if account["accountClass"] == "system":
        raise ValidationError("System Accounts may only be used for transfers", field=f"{fieldPrefix}accountId")
    if categoryId in (None, ""):
        raise ValidationError("Choose a category.", field="categoryId")
    category = getSelectableCategory(connection, categoryId)
    enteredAmountCents = parseMoneyCents(enteredAmount, field=f"{fieldPrefix}amount", label=f"{prefix}Amount")
    storedAmountCents = storedAmountForCategory(category["reportingRole"], enteredAmountCents)
    return (
        account["id"], transactionDate, description, storedAmountCents, category["id"],
        1 if pinned else 0,
    )


def transactionMovement(values):
    accountId, _, _, cents, _, _ = values
    return accountId, cents


def transferMovements(values):
    fromId, toId, _, _, cents = values
    return [(fromId, -cents), (toId, cents)]


def insertTransaction(connection, values):
    requireLedger(connection)
    return connection.execute(
        """INSERT INTO transactions (accountId, date, description, amountCents, categoryId, pinned)
           VALUES (?, ?, ?, ?, ?, ?) RETURNING id""", values,
    ).fetchone()["id"]


def postTransaction(connection, values, goalChoice):
    movement = transactionMovement(values)
    applyPostingGoals(connection, [movement], [(*movement, goalChoice)])
    return insertTransaction(connection, values)


def createTransaction(connection, accountId, transactionDate, description, categoryId, enteredAmount, pinned=False, *, goalChoice=None):
    requireLedger(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        transactionValues = prepareTransaction(
            connection, accountId, transactionDate, description, categoryId, enteredAmount, pinned
        )
        return postTransaction(connection, transactionValues, goalChoice)


def prepareReimbursement(connection, expenseCategoryId, accountId, transactionDate, description, amount):
    expenseCategory = connection.execute(
        "SELECT offerReimbursement FROM scopedcategories WHERE id = ?", (expenseCategoryId,)
    ).fetchone()
    if not expenseCategory["offerReimbursement"]:
        raise ValidationError("Reimbursement shortcut is not enabled for this category")
    reimbursementCategory = connection.execute(
        """SELECT c.id FROM scopedapplicationSettings AS s JOIN scopedcategories AS c ON c.id = s.value
           WHERE s.key = 'reimbursementCategoryId' AND c.active = 1 AND c.reportingRole = 'income'
             AND c.parentCategoryId IS NULL
             AND NOT EXISTS (SELECT 1 FROM scopedcategories child WHERE child.parentCategoryId = c.id)"""
    ).fetchone()
    if not reimbursementCategory:
        raise ValidationError("Select a valid Reimbursement Category in Settings")
    return prepareTransaction(
        connection, accountId, transactionDate, description,
        reimbursementCategory["id"], amount, reimbursement=True,
    )


def createTransactionWithReimbursement(
    connection, accountId, transactionDate, description, categoryId, enteredAmount, pinned,
    reimbursementAccountId, reimbursementDate, reimbursementDescription, reimbursementAmount, *, goalChoice=None, reimbursementGoalChoice=None,
):
    requireLedger(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        expenseValues = prepareTransaction(
            connection, accountId, transactionDate, description, categoryId, enteredAmount, pinned
        )
        reimbursementValues = prepareReimbursement(
            connection, expenseValues[4], reimbursementAccountId, reimbursementDate, reimbursementDescription, reimbursementAmount,
        )
        movements = [transactionMovement(expenseValues), transactionMovement(reimbursementValues)]
        applyPostingGoals(connection, movements, [(*movements[0], goalChoice), (*movements[1], reimbursementGoalChoice)])
        return insertTransaction(connection, expenseValues), insertTransaction(connection, reimbursementValues)


def createBulkTransactions(connection, transactionRows):
    requireLedger(connection)
    if not isinstance(transactionRows, list):
        raise ValidationError("Bulk rows must be a list")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        preparedRows = []
        rowErrors = []
        for rowNumber, transactionRow in enumerate(transactionRows, 1):
            if not isinstance(transactionRow, dict):
                rowErrors.append({"row": rowNumber, "error": "Row must be an object."})
                continue
            if any(key in transactionRow for key in ("transferId", "fromAccountId", "toAccountId")):
                rowErrors.append({"row": rowNumber, "error": "transfers are not supported in Bulk Entry"})
                continue
            nonDateValues = [
                transactionRow.get("accountId"), transactionRow.get("description"),
                transactionRow.get("categoryId"), transactionRow.get("amount"),
            ]
            if not any(str(value or "").strip() for value in nonDateValues):
                continue
            try:
                prepared = prepareTransaction(
                    connection, transactionRow.get("accountId"), transactionRow.get("date"),
                    transactionRow.get("description"), transactionRow.get("categoryId"),
                    transactionRow.get("amount"), False,
                )
                if prepared[3] == 0:
                    raise ValidationError("Amount must be nonzero", field="amount")
                preparedRows.append(prepared)
            except (ValidationError, TypeError, ValueError) as error:
                rowErrors.append({"row": rowNumber, "field": getattr(error, "field", None), "error": str(error)})
        if rowErrors:
            summary = "; ".join(f"Row {item['row']}: {item['error']}" for item in rowErrors)
            raise ValidationError(summary, rows=rowErrors)
        if not preparedRows:
            raise ValidationError("Enter at least one transaction")
        applyPostingGoals(connection, [transactionMovement(values) for values in preparedRows])
        connection.executemany(
            """
            INSERT INTO transactions
                (accountId, date, description, amountCents, categoryId, pinned)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            preparedRows,
        )
    return len(preparedRows)


def requireTransaction(connection, transactionId):
    row = connection.execute("SELECT * FROM scopedtransactions WHERE id = ?", (transactionId,)).fetchone()
    if not row:
        raise ValidationError("Transaction does not exist")
    return row


def updateTransaction(connection, transactionId, accountId, transactionDate, description, categoryId, enteredAmount, pinned=False):
    requireLedger(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = requireTransaction(connection, transactionId)
        if existing["transferId"]:
            raise ValidationError("Edit linked transfers through the transfer operation")
        validateDate(transactionDate, field="date")
        description = requireText(description, "Description", field="description")
        account = getAccount(connection, accountId)
        if not account["active"] and account["id"] != existing["accountId"]:
            raise ValidationError("Account is archived", field="accountId")
        if account["accountClass"] == "system":
            raise ValidationError("System Accounts may only be used for transfers")
        enteredAmountCents = parseMoneyCents(enteredAmount, field="amount")
        if categoryId in (None, ""):
            if existing["categoryId"] is not None:
                raise ValidationError("Choose a category.", field="categoryId")
            category = None
            storedAmountCents = enteredAmountCents
        else:
            category = getSelectableCategory(
                connection, categoryId,
                allowArchived=categoryIdentifier(connection, categoryId) == existing["categoryId"],
            )
            storedAmountCents = storedAmountForCategory(category["reportingRole"], enteredAmountCents)
        if category is not None:
            getSelectableCategory(connection, category["id"], allowArchived=category["id"] == existing["categoryId"])
        if category is not None:
            applyPostingGoals(connection, [(existing["accountId"], -existing["amountCents"]), (account["id"], storedAmountCents)])
        connection.execute(
            """
            UPDATE transactions
            SET accountId = ?, date = ?, description = ?, amountCents = ?, categoryId = ?, pinned = ?
            WHERE ledgerId = currentLedgerId() AND (id = ?
            )""",
            (account["id"], transactionDate, description, storedAmountCents,
             category["id"] if category else None, 1 if pinned else 0, transactionId),
        )


def deleteTransaction(connection, transactionId):
    requireLedger(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = requireTransaction(connection, transactionId)
        linkedIds = [transactionId]
        if existing["transferId"]:
            posted = connection.execute(
                "SELECT id, accountId, amountCents FROM scopedtransactions WHERE transferId = ?", (existing["transferId"],)
            ).fetchall()
            linkedIds = [row["id"] for row in posted]
            applyPostingGoals(connection, [(row["accountId"], -row["amountCents"]) for row in posted])
        elif existing["categoryId"] is not None:
            applyPostingGoals(connection, [(existing["accountId"], -existing["amountCents"])])
        connection.executemany(
            "UPDATE simulatorRows SET executed = 0, executedTransactionId = NULL WHERE ledgerId = currentLedgerId() AND (executedTransactionId = ?)",
            ((linkedId,) for linkedId in linkedIds),
        )
        if existing["transferId"]:
            connection.execute(
                "DELETE FROM transactions WHERE ledgerId = currentLedgerId() AND (transferId = ?)", (existing["transferId"],)
            )
        else:
            connection.execute("DELETE FROM transactions WHERE ledgerId = currentLedgerId() AND (id = ?)", (transactionId,))


def defaultTransferDescription(destination):
    name = destination["name"].strip()
    if destination["accountClass"] == "credit":
        suffix = " Card" if destination["accountSubtype"] == "Credit Card" and not re.search(r"\bcard$", name, re.IGNORECASE | re.ASCII) else ""
        return f"{name}{suffix} Payment"
    return f"Transfer to {name}"


def prepareTransfer(connection, transactionDate, fromAccountId, toAccountId, enteredAmount, description):
    requireLedger(connection)
    validateDate(transactionDate, field="date")
    description = requireText(description, "Description", field="description")
    amountCents = parseMoneyCents(enteredAmount, positiveOnly=True, field="amount")
    fromAccount = getAccount(connection, fromAccountId, activeRequired=True, field="fromAccountId", label="From Account")
    toAccount = getAccount(connection, toAccountId, activeRequired=True, field="toAccountId", label="To Account")
    if fromAccount["id"] == toAccount["id"]:
        raise ValidationError("Choose a different To Account.", field="toAccountId")
    return fromAccount["id"], toAccount["id"], transactionDate, description, amountCents


def validTransferRows(rows):
    return (
        len(rows) == 2 and bool(rows[0]["transferId"])
        and rows[0]["transferId"] == rows[1]["transferId"]
        and rows[0]["amountCents"] != 0
        and sum(row["amountCents"] for row in rows) == 0
        and rows[0]["accountId"] != rows[1]["accountId"]
        and rows[0]["date"] == rows[1]["date"]
        and rows[0]["description"] == rows[1]["description"]
        and all(row["categoryId"] is None for row in rows)
    )


def insertTransfer(connection, values, transferId=None):
    requireLedger(connection)
    fromId, toId, transactionDate, description, amountCents = values
    transferId = transferId or str(uuid4())
    statement = "INSERT INTO transactions (accountId, date, description, amountCents, categoryId, transferId) VALUES (?, ?, ?, ?, NULL, ?)"
    sourceId = connection.execute(statement + " RETURNING id", (fromId, transactionDate, description, -amountCents, transferId)).fetchone()["id"]
    connection.execute(statement, (toId, transactionDate, description, amountCents, transferId))
    return transferId, sourceId


def postTransfer(connection, values, fromGoalChoice, toGoalChoice):
    movements = transferMovements(values)
    applyPostingGoals(connection, movements, [(*movements[0], fromGoalChoice), (*movements[1], toGoalChoice)])
    return insertTransfer(connection, values)


def createTransfer(connection, transactionDate, fromAccountId, toAccountId, enteredAmount, description="Transfer", *, fromGoalChoice=None, toGoalChoice=None):
    requireLedger(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        values = prepareTransfer(connection, transactionDate, fromAccountId, toAccountId, enteredAmount, description)
        return postTransfer(connection, values, fromGoalChoice, toGoalChoice)[0]


def prepareRevisedTransfer(connection, transactionDate, fromAccountId, toAccountId, enteredAmount, description):
    # Edits and Simulator recordings validate both IDs before checking account availability.
    validateDate(transactionDate)
    description = requireText(description, "Description")
    amountCents = parseMoneyCents(enteredAmount, positiveOnly=True)
    selectedFromAccountId = accountIdentifier(connection, fromAccountId, "Transfer Account IDs must be UUIDs")
    selectedToAccountId = accountIdentifier(connection, toAccountId, "Transfer Account IDs must be UUIDs")
    if selectedFromAccountId == selectedToAccountId:
        raise ValidationError("Transfer accounts must be different")
    return selectedFromAccountId, selectedToAccountId, transactionDate, description, amountCents


def updateTransfer(connection, transferId, transactionDate, fromAccountId, toAccountId, enteredAmount, description="Transfer"):
    requireLedger(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        transferRows = connection.execute(
            "SELECT * FROM scopedtransactions WHERE transferId = ? ORDER BY amountCents", (transferId,)
        ).fetchall()
        if not validTransferRows(transferRows):
            raise ValidationError("Transfer is incomplete or invalid")
        values = prepareRevisedTransfer(connection, transactionDate, fromAccountId, toAccountId, enteredAmount, description)
        fromId, toId = values[:2]
        currentAccountIds = {row["accountId"] for row in transferRows}
        getAccount(connection, fromId, activeRequired=fromId not in currentAccountIds, field="fromAccountId", label="From Account")
        getAccount(connection, toId, activeRequired=toId not in currentAccountIds, field="toAccountId", label="To Account")
        linkedSimulatorRowIds = [row["id"] for row in connection.execute(
            "SELECT id FROM scopedsimulatorRows WHERE executedTransactionId IN (?, ?)",
            (transferRows[0]["id"], transferRows[1]["id"]),
        )]
        movements = [(row["accountId"], -row["amountCents"]) for row in transferRows]
        applyPostingGoals(connection, movements + transferMovements(values))
        connection.execute("DELETE FROM transactions WHERE ledgerId = currentLedgerId() AND (transferId = ?)", (transferId,))
        _, sourceTransactionId = insertTransfer(connection, values, transferId)
        if linkedSimulatorRowIds:
            connection.executemany(
                "UPDATE simulatorRows SET executed = 1, executedTransactionId = ? WHERE ledgerId = currentLedgerId() AND (id = ?)",
                ((sourceTransactionId, rowId) for rowId in linkedSimulatorRowIds),
            )


def creditLimitValue(accountClass, accountSubtype, creditLimit):
    if accountClass != "credit" or accountSubtype != "Credit Card":
        return None
    if creditLimit in (None, ""):
        return None
    return parseMoneyCents(creditLimit, positiveOnly=True)


def utilizationWarningValue(accountClass, accountSubtype, creditLimitCents, warningPercent):
    if accountClass != "credit" or accountSubtype != "Credit Card" or creditLimitCents is None:
        return None
    if warningPercent in (None, ""):
        return None
    text = str(warningPercent).strip()
    if not re.fullmatch(r"\d{1,3}(?:\.\d{1,2})?", text):
        raise ValidationError("Utilization Warning must be from 0.01 through 100.00 with at most two decimal places")
    whole, _, fraction = text.partition(".")
    basisPoints = int(whole) * 100 + int((fraction + "00")[:2])
    if not 1 <= basisPoints <= 10000:
        raise ValidationError("Utilization Warning must be from 0.01 through 100.00")
    return basisPoints


def utilizationWarningHelper(creditLimit, warningPercent):
    creditLimitCents = creditLimitValue("credit", "Credit Card", creditLimit)
    basisPoints = utilizationWarningValue("credit", "Credit Card", creditLimitCents, warningPercent)
    if creditLimitCents is None or basisPoints is None:
        return None
    return (creditLimitCents * basisPoints + 9999) // 10000


def cashMinimumValues(accountClass, minimumBalance, minimumCautionPercent):
    if accountClass != "cash" or minimumBalance in (None, ""):
        return None, None
    minimumBalanceCents = parseMoneyCents(minimumBalance)
    if minimumBalanceCents == 0:
        return None, None
    if minimumBalanceCents < 0:
        raise ValidationError("Minimum Balance cannot be negative")
    rawPercent = 25 if minimumCautionPercent in (None, "") else minimumCautionPercent
    try:
        cautionPercent = int(rawPercent)
    except (TypeError, ValueError) as error:
        raise ValidationError("Caution Range must be a nonnegative whole-number percentage") from error
    if isinstance(rawPercent, bool) or str(rawPercent).strip() != str(cautionPercent) or cautionPercent < 0:
        raise ValidationError("Caution Range must be a nonnegative whole-number percentage")
    return minimumBalanceCents, cautionPercent


def utilizationStatus(owedCents, limitCents, accessibleLabel, preferences=None):
    if not limitCents:
        return None
    owedCents = max(0, owedCents)
    basisPoints = (owedCents * 10000 + limitCents // 2) // limitCents
    percentageLabel = f"{formatLedgerNumber(basisPoints, preferences, grouped=False)}%"
    # Classify the exact ratio; display rounding must never change threshold state.
    state = "green" if owedCents * 100 < limitCents * 30 else "yellow" if owedCents * 100 < limitCents * 50 else "red"
    return {
        "basisPoints": basisPoints,
        "label": percentageLabel,
        "accessibleLabel": f"{accessibleLabel}: {percentageLabel}",
        "state": state,
    }


def minimumStatus(minimumBalanceCents, cautionPercent, balanceCents, preferences=None):
    if minimumBalanceCents is None:
        return None
    greenThresholdCents = (minimumBalanceCents * (100 + cautionPercent) + 99) // 100
    differenceCents = balanceCents - minimumBalanceCents
    state = "green" if balanceCents >= greenThresholdCents else "yellow" if balanceCents >= minimumBalanceCents else "red"
    if differenceCents == 0:
        label = "At minimum"
    elif differenceCents > 0:
        label = f"{formatLedgerMoney(differenceCents, preferences)} above minimum"
    else:
        label = f"{formatLedgerMoney(-differenceCents, preferences)} below minimum"
    return {"state": state, "label": label, "greenThresholdCents": greenThresholdCents}


def validateAccountFields(name, accountClass, accountSubtype, pinnedForSelection=False):
    if type(pinnedForSelection) is not bool:
        raise ValidationError("Pin in account selectors must be Boolean")
    name = requireText(name, "Account name")
    if name.casefold() == "external":
        raise ValidationError("External is reserved for the built-in System Account")
    if accountClass not in ("cash", "credit"):
        raise ValidationError("Account class must be cash or credit")
    accountSubtype = accountSubtype or None
    if accountClass == "credit" and accountSubtype not in (None, "Credit Card", "Personal Loan", "Other"):
        raise ValidationError("Credit account subtype is invalid")
    if accountClass == "cash" and accountSubtype not in (None, "checking", "savings", "other"):
        raise ValidationError("Cash account subtype is invalid")
    return name, accountSubtype


def createAccount(connection, name, accountClass, accountSubtype=None, displayOrder=0, openingBalance=None, creditLimit=None, minimumBalance=None, minimumCautionPercent=None, utilizationWarning=None, pinnedForSelection=False):
    requireLedger(connection)
    name, accountSubtype = validateAccountFields(name, accountClass, accountSubtype, pinnedForSelection)
    displayOrder = integerFieldValue(displayOrder, "Display order must be an integer")
    openingAmountCents = 0
    creditLimitCents = creditLimitValue(accountClass, accountSubtype, creditLimit)
    utilizationWarningBasisPoints = utilizationWarningValue(accountClass, accountSubtype, creditLimitCents, utilizationWarning)
    minimumBalanceCents, minimumCautionPercent = cashMinimumValues(accountClass, minimumBalance, minimumCautionPercent)
    if openingBalance not in (None, ""):
        openingAmountCents = parseMoneyCents(openingBalance)
        if accountClass == "credit":
            if openingAmountCents < 0:
                raise ValidationError("Credit opening amount owed cannot be negative")
            openingAmountCents = -openingAmountCents
    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO accounts (
                    name, accountClass, accountSubtype, displayOrder, balanceOffsetCents, creditLimitCents,
                    minimumBalanceCents, minimumCautionPercent, utilizationWarningBasisPoints, pinnedForSelection
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
                """,
                (name, accountClass, accountSubtype, displayOrder, openingAmountCents, creditLimitCents,
                 minimumBalanceCents, minimumCautionPercent, utilizationWarningBasisPoints, int(pinnedForSelection)),
            )
            accountId = cursor.fetchone()["id"]
        return accountId
    except sqlite3.IntegrityError as error:
        raise ValidationError("Account name must be unique") from error


def updateAccount(connection, accountId, name, accountClass, accountSubtype=None, displayOrder=0, active=True, creditLimit=None, minimumBalance=None, minimumCautionPercent=None, utilizationWarning=None, pinnedForSelection=None):
    requireLedger(connection)
    existingAccount = getAccount(connection, accountId)
    if pinnedForSelection is None:
        pinnedForSelection = bool(existingAccount["pinnedForSelection"])
    if not existingAccount["active"] and not active and pinnedForSelection:
        raise ValidationError("Archived Accounts cannot be pinned")
    if existingAccount["accountClass"] == "system":
        raise ValidationError("System Accounts are managed by No Part Finance and cannot be modified")
    name, accountSubtype = validateAccountFields(name, accountClass, accountSubtype, pinnedForSelection)
    creditLimitCents = creditLimitValue(accountClass, accountSubtype, creditLimit)
    utilizationWarningBasisPoints = utilizationWarningValue(accountClass, accountSubtype, creditLimitCents, utilizationWarning)
    minimumBalanceCents, minimumCautionPercent = cashMinimumValues(accountClass, minimumBalance, minimumCautionPercent)
    if not active and connection.execute(
        """SELECT 1 FROM scopedsinkingFundPlans p JOIN scopedtransactionTemplates tt ON tt.id = p.templateId
           WHERE p.active = 1 AND tt.accountId = ?""", (accountId,)
    ).fetchone():
        raise ValidationError("Archive or remove the active Sinking Fund plan before archiving this account")
    if not active and connection.execute(
        """SELECT 1 FROM expectedIncomePlans p JOIN scopedtransactionTemplates tt ON tt.id = p.templateId
           WHERE p.active = 1 AND tt.accountId = ?""", (accountId,)
    ).fetchone():
        raise ValidationError("Archive or remove the active expected income plan before archiving this account")
    if connection.execute(
        "SELECT 1 FROM scopedplannedCreditPayments WHERE active = 1 AND accountId = ?", (accountId,)
    ).fetchone() and (not active or accountClass != "credit" or accountSubtype not in {"Credit Card", "Personal Loan"}):
        raise ValidationError("Archive or remove the active planned debt payment before changing this account")
    try:
        displayOrder = integerFieldValue(displayOrder, "Display order must be an integer")
        activeValue = 1 if active else 0
        with connection:
            connection.execute(
                """
                UPDATE accounts
                SET name = ?, accountClass = ?, accountSubtype = ?, displayOrder = ?, active = ?, creditLimitCents = ?,
                    minimumBalanceCents = ?, minimumCautionPercent = ?, utilizationWarningBasisPoints = ?, pinnedForSelection = ?
                WHERE ledgerId = currentLedgerId() AND (id = ?
                )""",
                (name, accountClass, accountSubtype, displayOrder, activeValue, creditLimitCents,
                 minimumBalanceCents, minimumCautionPercent, utilizationWarningBasisPoints, int(pinnedForSelection and active), accountId),
            )
    except sqlite3.IntegrityError as error:
        if "savings goals first" in str(error):
            raise ValidationError(str(error)) from error
        raise ValidationError("Account name must be unique") from error


def reconcileAccountBalance(connection, accountId, actualBalance):
    requireLedger(connection)
    account = getAccount(connection, accountId)
    if account["accountClass"] == "system":
        raise ValidationError("System Accounts cannot be reconciled")
    actualBalanceCents = parseMoneyCents(actualBalance)
    if account["accountClass"] == "credit":
        if actualBalanceCents < 0:
            raise ValidationError("Credit amount owed cannot be negative")
        actualBalanceCents = -actualBalanceCents
    transactionBalanceCents = connection.execute(
        "SELECT COALESCE(SUM(amountCents), 0) FROM scopedtransactions WHERE accountId = ?",
        (accountId,),
    ).fetchone()[0]
    currentBalanceCents = account["balanceOffsetCents"] + transactionBalanceCents
    differenceCents = actualBalanceCents - currentBalanceCents
    newOffsetCents = account["balanceOffsetCents"] + differenceCents
    with connection:
        connection.execute(
            "UPDATE accounts SET balanceOffsetCents = ? WHERE ledgerId = currentLedgerId() AND (id = ?)",
            (newOffsetCents, accountId),
        )
    return newOffsetCents, differenceCents


def categoryHasActiveSinkingFund(connection, categoryId):
    return connection.execute(
        """SELECT 1 FROM scopedsinkingFundPlans p JOIN scopedtransactionTemplates tt ON tt.id = p.templateId
           WHERE p.active = 1 AND tt.categoryId = ?""", (categoryId,)
    ).fetchone() is not None


def validateRollupParent(connection, parentCategoryId):
    requireLedger(connection)
    if not parentCategoryId:
        return
    parent = connection.execute("SELECT * FROM scopedcategories WHERE id = ?", (parentCategoryId,)).fetchone()
    if not parent or parent["parentCategoryId"] is not None or parent["reportingRole"] != "expense":
        raise ValidationError("Parent must be an existing top-level category")
    if connection.execute("SELECT 1 FROM scopedtransactions WHERE categoryId = ? LIMIT 1", (parentCategoryId,)).fetchone():
        raise ValidationError("A category with transaction history cannot become a rollup. Create an empty parent and move this category beneath it instead.")
    if connection.execute("SELECT 1 FROM scopedtransactionTemplates WHERE categoryId = ? LIMIT 1", (parentCategoryId,)).fetchone():
        raise ValidationError("Change or remove Template references before making this category a rollup")
    if connection.execute("SELECT 1 FROM scopedflexibleCategoryBudgets WHERE categoryId = ? LIMIT 1", (parentCategoryId,)).fetchone():
        raise ValidationError("Change or remove Flexible Category Budget references before making this category a rollup")


def createCategory(connection, name, parentCategoryId=None, displayOrder=0, offerReimbursement=False, reportingRole="expense"):
    requireLedger(connection)
    name = requireText(name, "Category name")
    parentCategoryId = categoryIdentifier(connection, parentCategoryId, "Parent Category ID must be a UUID", optional=True)
    if reportingRole not in ("expense", "income"):
        raise ValidationError("Reporting role must be Expense or Income")
    if reportingRole == "income" and parentCategoryId:
        raise ValidationError("Income categories must be standalone")
    if parentCategoryId:
        if categoryHasActiveSinkingFund(connection, parentCategoryId):
            raise ValidationError("Archive or remove the active Sinking Fund plan before making its category a rollup")
        if connection.execute(
            "SELECT 1 FROM scopedflexibleCategoryBudgets WHERE active = 1 AND categoryId = ?", (parentCategoryId,)
        ).fetchone():
            raise ValidationError("Remove the active flexible category budget before making its category a rollup")
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            validateRollupParent(connection, parentCategoryId)
            cursor = connection.execute(
                "INSERT INTO categories (name, parentCategoryId, displayOrder, offerReimbursement, reportingRole) VALUES (?, ?, ?, ?, ?) RETURNING id",
                (name, parentCategoryId, integerFieldValue(displayOrder, "Display order must be an integer"), 1 if offerReimbursement else 0, reportingRole),
            )
            categoryId = cursor.fetchone()["id"]
        return categoryId
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
            raise ValidationError("That category name is already in use.", field="name") from error
        raise


def updateCategory(connection, categoryId, name, parentCategoryId=None, displayOrder=0, active=True, offerReimbursement=False, reportingRole="expense"):
    requireLedger(connection)
    category = connection.execute(
        "SELECT * FROM scopedcategories WHERE id = ?", (categoryId,)
    ).fetchone()
    if not category:
        raise ValidationError("Category does not exist")
    name = requireText(name, "Category name")
    if reportingRole not in ("expense", "income"):
        raise ValidationError("Reporting role must be Expense or Income")
    parentCategoryId = categoryIdentifier(connection, parentCategoryId, "Parent Category ID must be a UUID", optional=True)
    if parentCategoryId == category["id"]:
        raise ValidationError("A category cannot be its own parent")
    hasChildren = connection.execute(
        "SELECT 1 FROM scopedcategories WHERE parentCategoryId = ? LIMIT 1", (categoryId,)
    ).fetchone()
    configured = connection.execute("SELECT 1 FROM scopedapplicationSettings WHERE key = 'reimbursementCategoryId' AND value = ?", (str(categoryId),)).fetchone()
    if configured and (not active or reportingRole != "income" or parentCategoryId):
        raise ValidationError("Choose another Reimbursement Category before changing this category")
    if reportingRole != category["reportingRole"] and connection.execute("SELECT 1 FROM scopedtransactions WHERE categoryId = ? LIMIT 1", (categoryId,)).fetchone():
        raise ValidationError("Reporting Role cannot change after a category has transactions")
    if reportingRole == "income" and (parentCategoryId or hasChildren):
        raise ValidationError("Income categories must be standalone")
    if categoryHasActiveSinkingFund(connection, categoryId) and (not active or reportingRole != "expense" or parentCategoryId):
        raise ValidationError("Archive or remove the active Sinking Fund plan before changing this category")
    if connection.execute(
        "SELECT 1 FROM scopedflexibleCategoryBudgets WHERE active = 1 AND categoryId = ?", (categoryId,)
    ).fetchone() and (not active or reportingRole != "expense" or parentCategoryId or hasChildren):
        raise ValidationError("Remove the active flexible category budget before changing this category")
    if connection.execute(
        """SELECT 1 FROM expectedIncomePlans p JOIN scopedtransactionTemplates tt ON tt.id = p.templateId
           WHERE p.active = 1 AND tt.categoryId = ?""", (categoryId,)
    ).fetchone() and (not active or reportingRole != "income" or parentCategoryId or hasChildren):
        raise ValidationError("Archive or remove the active expected income plan before changing this category")
    if parentCategoryId and categoryHasActiveSinkingFund(connection, parentCategoryId):
        raise ValidationError("Archive or remove the active Sinking Fund plan before making its category a rollup")
    if parentCategoryId and hasChildren:
        raise ValidationError("A rollup category cannot become a child")
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            validateRollupParent(connection, parentCategoryId)
            connection.execute(
                """
                UPDATE categories
                SET name = ?, parentCategoryId = ?, displayOrder = ?, active = ?, offerReimbursement = ?, reportingRole = ?
                WHERE ledgerId = currentLedgerId() AND (id = ?
                )""",
                (name, parentCategoryId, integerFieldValue(displayOrder, "Display order must be an integer"), 1 if active else 0, 1 if offerReimbursement else 0, reportingRole, categoryId),
            )
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
            raise ValidationError("That category name is already in use.", field="name") from error
        raise


def deleteCategory(connection, categoryId):
    requireLedger(connection)
    category = connection.execute("SELECT * FROM scopedcategories WHERE id = ?", (categoryId,)).fetchone()
    if not category:
        raise ValidationError("Category does not exist")
    if connection.execute("SELECT 1 FROM scopedapplicationSettings WHERE key = 'reimbursementCategoryId' AND value = ?", (str(categoryId),)).fetchone():
        raise ValidationError("Choose another Reimbursement Category before deleting this category")
    if connection.execute("SELECT 1 FROM scopedtransactions WHERE categoryId = ? LIMIT 1", (categoryId,)).fetchone():
        raise ValidationError("Category cannot be deleted because transactions reference it")
    if connection.execute("SELECT 1 FROM scopedcategories WHERE parentCategoryId = ? LIMIT 1", (categoryId,)).fetchone():
        raise ValidationError("Category cannot be deleted because it has child categories")
    if connection.execute("SELECT 1 FROM scopedflexibleCategoryBudgets WHERE categoryId = ? LIMIT 1", (categoryId,)).fetchone():
        raise ValidationError("Delete the flexible category budget before deleting this category")
    with connection:
        connection.execute("UPDATE transactionTemplates SET categoryId = NULL WHERE ledgerId = currentLedgerId() AND (categoryId = ?)", (categoryId,))
        connection.execute("DELETE FROM categories WHERE ledgerId = currentLedgerId() AND (id = ?)", (categoryId,))


def reportingPeriod(period, startDate=None, endDate=None, today=None, fiscalYearStartMonth=1):
    today = today or date.today()
    if period == "thisMonth":
        periodStart = today.replace(day=1)
        periodEnd = today.replace(day=monthrange(today.year, today.month)[1])
    elif period == "lastMonth":
        periodEnd = today.replace(day=1) - timedelta(days=1)
        periodStart = periodEnd.replace(day=1)
    elif period in ("thisQuarter", "lastQuarter"):
        quarterStartMonth = ((today.month - 1) // 3) * 3 + 1
        currentQuarterStart = today.replace(month=quarterStartMonth, day=1)
        if period == "thisQuarter":
            periodStart = currentQuarterStart
            quarterEndMonth = quarterStartMonth + 2
            periodEnd = periodStart.replace(
                month=quarterEndMonth, day=monthrange(periodStart.year, quarterEndMonth)[1]
            )
        else:
            periodEnd = currentQuarterStart - timedelta(days=1)
            periodStart = periodEnd.replace(month=periodEnd.month - 2, day=1)
    elif period in ("fiscalYearToDate", "lastFiscalYear"):
        fiscalYear = today.year - int(today.month < fiscalYearStartMonth)
        fiscalStart = date(fiscalYear, fiscalYearStartMonth, 1)
        if period == "fiscalYearToDate":
            periodStart, periodEnd = fiscalStart, today
        else:
            periodStart = fiscalStart.replace(year=fiscalYear - 1)
            periodEnd = fiscalStart - timedelta(days=1)
    elif period == "yearToDate":
        periodStart = today.replace(month=1, day=1)
        periodEnd = today
    elif period == "lastYear":
        periodEnd = today.replace(month=1, day=1) - timedelta(days=1)
        periodStart = periodEnd.replace(month=1, day=1)
    elif period == "last30Days":
        periodStart = today - timedelta(days=29)
        periodEnd = today
    elif period.startswith("month:"):
        try:
            monthDate = datetime.strptime(period.removeprefix("month:"), "%Y-%m").date()
        except ValueError as error:
            raise ValidationError("Calendar month is invalid") from error
        periodStart = monthDate.replace(day=1)
        periodEnd = monthDate.replace(day=monthrange(monthDate.year, monthDate.month)[1])
    elif period == "custom":
        validateDate(startDate, field="startDate", label="Start date")
        validateDate(endDate, field="endDate", label="End date")
        periodStart = datetime.strptime(startDate, "%Y-%m-%d").date()
        periodEnd = datetime.strptime(endDate, "%Y-%m-%d").date()
        if periodStart > periodEnd:
            raise ValidationError("Start date must not be after end date.", field="endDate")
    else:
        raise ValidationError("Reporting period is invalid")
    dayCount = (periodEnd - periodStart).days + 1
    if period in ("thisMonth", "thisQuarter"):
        dayCount = (today - periodStart).days + 1
    return periodStart.isoformat(), periodEnd.isoformat(), dayCount


def roundedPerDayCents(amountCents, dayCount):
    return int(
        (Decimal(amountCents) / Decimal(dayCount)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )


def percentageHundredths(numerator, denominator):
    if denominator <= 0:
        return None
    return int(
        (Decimal(numerator) * Decimal(10000) / Decimal(denominator)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )


def accountChangeGroups(accountResults):
    groups = []
    for accountClass, label in (("cash", "Cash Accounts"), ("credit", "Credit Cards and Loans")):
        groupAccounts = [account for account in accountResults if account["accountClass"] == accountClass]
        if groupAccounts:
            groups.append({
                "accountClass": accountClass,
                "label": label,
                "amountCents": sum(account["amountCents"] for account in groupAccounts),
                "accounts": groupAccounts,
            })
    return groups


def lastYearHasTransactions(connection, today):
    lastYearStart, lastYearEnd, _ = reportingPeriod("lastYear", today=today)
    return connection.execute(
        "SELECT 1 FROM scopedtransactions WHERE date BETWEEN ? AND ? LIMIT 1",
        (lastYearStart, lastYearEnd),
    ).fetchone() is not None


def expenseBreakdowns(connection, periodStart, periodEnd, categoryResults, accountResults):
    expenseAccountCategoryRows = connection.execute(
        """
        SELECT t.accountId, t.categoryId, -SUM(t.amountCents) AS amountCents
        FROM scopedtransactions AS t
        JOIN scopedcategories AS c ON c.id = t.categoryId
        WHERE t.transferId IS NULL
          AND c.reportingRole = 'expense'
          AND t.date BETWEEN ? AND ?
        GROUP BY t.accountId, t.categoryId
        """,
        (periodStart, periodEnd),
    ).fetchall()
    categoryById = {row["id"]: row for row in categoryResults}
    categoryOrder = []
    for category in [row for row in categoryResults if row["parentCategoryId"] is None]:
        categoryOrder.append(category["id"])
        categoryOrder.extend(
            row["id"] for row in categoryResults if row["parentCategoryId"] == category["id"]
        )
    categoryOrderIndex = {categoryId: index for index, categoryId in enumerate(categoryOrder)}
    accountById = {row["id"]: row for row in accountResults}
    accountOrderIndex = {row["id"]: index for index, row in enumerate(accountResults)}
    pairsByAccount = {}
    pairsByCategory = {}
    for row in expenseAccountCategoryRows:
        category = categoryById[row["categoryId"]]
        parent = categoryById.get(category["parentCategoryId"])
        account = accountById[row["accountId"]]
        pairsByAccount.setdefault(row["accountId"], []).append({
            "id": category["id"],
            "name": category["name"],
            "displayName": f"{parent['name']} › {category['name']}" if parent else category["name"],
            "amountCents": row["amountCents"],
            "isZero": row["amountCents"] == 0,
        })
        pairsByCategory.setdefault(row["categoryId"], []).append({
            "id": account["id"],
            "name": account["name"],
            "active": account["active"],
            "amountCents": row["amountCents"],
            "isZero": row["amountCents"] == 0,
        })
    expensesByAccountAndCategory = []
    for account in accountResults:
        representedCategories = pairsByAccount.get(account["id"], [])
        if not representedCategories:
            continue
        representedCategories.sort(key=lambda row: categoryOrderIndex[row["id"]])
        expensesByAccountAndCategory.append({
            "id": account["id"],
            "name": account["name"],
            "active": account["active"],
            "amountCents": sum(row["amountCents"] for row in representedCategories),
            "categories": representedCategories,
        })
    expensesByCategoryAndAccount = []
    for categoryId in categoryOrder:
        representedAccounts = pairsByCategory.get(categoryId, [])
        if not representedAccounts:
            continue
        representedAccounts.sort(key=lambda row: accountOrderIndex[row["id"]])
        category = categoryById[categoryId]
        parent = categoryById.get(category["parentCategoryId"])
        expensesByCategoryAndAccount.append({
            "id": category["id"],
            "name": category["name"],
            "displayName": f"{parent['name']} › {category['name']}" if parent else category["name"],
            "amountCents": sum(row["amountCents"] for row in representedAccounts),
            "accounts": representedAccounts,
        })
    return expensesByAccountAndCategory, expensesByCategoryAndAccount


def dashboardReport(connection, period="thisMonth", startDate=None, endDate=None, today=None):
    requireLedger(connection)
    today = today or date.today()
    periodStart, periodEnd, dayCount = reportingPeriod(
        period, startDate, endDate, today, ledgerPreferences(connection)["fiscalYearStartMonth"]
    )
    lastYearAvailable = lastYearHasTransactions(connection, today)
    invalidRollups = connection.execute(
        """SELECT c.name FROM scopedcategories c
           WHERE EXISTS (SELECT 1 FROM scopedcategories child WHERE child.parentCategoryId = c.id)
             AND EXISTS (SELECT 1 FROM scopedtransactions t WHERE t.categoryId = c.id)
           ORDER BY c.displayOrder, c.name, c.id"""
    ).fetchall()
    categoryReportingError = None
    if invalidRollups:
        categoryNames = ", ".join(f'"{row["name"]}"' for row in invalidRollups)
        categoryReportingError = (
            f"Category {categoryNames} has transactions assigned directly to a rollup. "
            "Edit those transactions to select valid categories before viewing this category breakdown."
        )
    categoryRows = connection.execute(
        """
        SELECT c.id, c.name, c.parentCategoryId, c.displayOrder, c.reportingRole,
               COALESCE(SUM(t.amountCents), 0) AS storedAmountCents
        FROM scopedcategories AS c
        LEFT JOIN scopedtransactions AS t
          ON t.categoryId = c.id
         AND t.transferId IS NULL
         AND t.date BETWEEN ? AND ?
        GROUP BY c.id
        ORDER BY c.displayOrder, c.name
        """,
        (periodStart, periodEnd),
    ).fetchall()
    incomeCents = sum(
        row["storedAmountCents"] for row in categoryRows if row["reportingRole"] == "income"
    )
    expenseRows = [row for row in categoryRows if row["reportingRole"] == "expense"]
    expensesCents = -sum(row["storedAmountCents"] for row in expenseRows)
    categoryResults = []
    for row in expenseRows:
        amountCents = -row["storedAmountCents"]
        categoryResults.append({
            "id": row["id"],
            "name": row["name"],
            "parentCategoryId": row["parentCategoryId"],
            "displayOrder": row["displayOrder"],
            "reportingRole": row["reportingRole"],
            "amountCents": amountCents,
            "percentageHundredths": percentageHundredths(amountCents, expensesCents),
            "perDayCents": roundedPerDayCents(amountCents, dayCount),
        })
    for rollup in [row for row in categoryResults if row["parentCategoryId"] is None]:
        childAmountCents = sum(
            row["amountCents"] for row in categoryResults
            if row["parentCategoryId"] == rollup["id"]
        )
        if any(row["parentCategoryId"] == rollup["id"] for row in categoryResults):
            rollup["amountCents"] = childAmountCents
            rollup["percentageHundredths"] = percentageHundredths(childAmountCents, expensesCents)
            rollup["perDayCents"] = roundedPerDayCents(childAmountCents, dayCount)
    accountRows = connection.execute(
        """
        SELECT a.id, a.name, a.accountClass, a.active, a.displayOrder,
               COALESCE(SUM(CASE WHEN c.reportingRole = 'expense' THEN t.amountCents ELSE 0 END), 0)
                   AS expenseStoredAmountCents,
               COALESCE(SUM(CASE WHEN c.reportingRole = 'income' THEN t.amountCents ELSE 0 END), 0)
                   AS incomeStoredAmountCents,
               COUNT(CASE WHEN c.reportingRole = 'expense' THEN 1 END) AS expenseCount,
               COUNT(CASE WHEN c.reportingRole = 'income' THEN 1 END) AS incomeCount
        FROM scopedaccounts AS a
        LEFT JOIN scopedtransactions AS t
          ON t.accountId = a.id
         AND t.transferId IS NULL
         AND t.categoryId IS NOT NULL
         AND t.date BETWEEN ? AND ?
        LEFT JOIN scopedcategories AS c ON c.id = t.categoryId
        WHERE a.accountClass IN ('cash', 'credit')
        GROUP BY a.id
        HAVING a.active = 1 OR expenseCount > 0 OR incomeCount > 0
        ORDER BY CASE a.accountClass WHEN 'cash' THEN 0 ELSE 1 END,
                 LOWER(a.name), a.id
        """,
        (periodStart, periodEnd),
    ).fetchall()
    accountResults = []
    incomeAccountResults = []
    netChangeAccountResults = []
    for row in accountRows:
        expenseAmountCents = -row["expenseStoredAmountCents"]
        incomeAmountCents = row["incomeStoredAmountCents"]
        netChangeCents = row["expenseStoredAmountCents"] + row["incomeStoredAmountCents"]
        accountDetails = {
            "id": row["id"], "name": row["name"], "active": row["active"],
            "displayOrder": row["displayOrder"], "accountClass": row["accountClass"],
        }
        if row["active"] or row["expenseCount"]:
            accountResults.append({
                **accountDetails, "amountCents": expenseAmountCents,
                "percentageHundredths": percentageHundredths(expenseAmountCents, expensesCents),
            })
        if row["active"] or row["incomeCount"]:
            incomeAccountResults.append({
                **accountDetails, "amountCents": incomeAmountCents,
                "percentageHundredths": percentageHundredths(incomeAmountCents, incomeCents),
            })
        netChangeAccountResults.append({
            **accountDetails, "amountCents": netChangeCents, "isZero": netChangeCents == 0,
        })
    netChangeGroups = accountChangeGroups(netChangeAccountResults)
    balanceChangeRows = connection.execute(
        """
        SELECT a.id, a.name, a.accountClass, a.active, a.displayOrder,
               SUM(t.amountCents) AS ledgerChangeCents
        FROM scopedaccounts AS a
        JOIN scopedtransactions AS t ON t.accountId = a.id
        WHERE t.date BETWEEN ? AND ? AND a.accountClass IN ('cash', 'credit')
        GROUP BY a.id
        ORDER BY CASE a.accountClass WHEN 'cash' THEN 0 ELSE 1 END,
                 LOWER(a.name), a.id
        """,
        (periodStart, periodEnd),
    ).fetchall()
    balanceChangeAccountResults = []
    for row in balanceChangeRows:
        displayChangeCents = (
            -row["ledgerChangeCents"] if row["accountClass"] == "credit"
            else row["ledgerChangeCents"]
        )
        balanceChangeAccountResults.append({
            "id": row["id"], "name": row["name"], "active": row["active"],
            "displayOrder": row["displayOrder"], "accountClass": row["accountClass"],
            "amountCents": displayChangeCents,
            "isZero": displayChangeCents == 0,
        })
    balanceChangeGroups = accountChangeGroups(balanceChangeAccountResults)
    expensesByAccountAndCategory, expensesByCategoryAndAccount = expenseBreakdowns(
        connection, periodStart, periodEnd, categoryResults, accountResults
    )
    return {
        "periodStart": periodStart,
        "periodEnd": periodEnd,
        "dayCount": dayCount,
        "lastYearAvailable": lastYearAvailable,
        "expensesCents": expensesCents,
        "incomeCents": incomeCents,
        "netCents": incomeCents - expensesCents,
        "spendingPercentageHundredths": percentageHundredths(expensesCents, incomeCents),
        "perDayCents": roundedPerDayCents(expensesCents, dayCount),
        "categories": [] if categoryReportingError else categoryResults,
        "categoryReportingError": categoryReportingError,
        "accountsByExpense": accountResults,
        "expensesByAccountAndCategory": expensesByAccountAndCategory,
        "expensesByCategoryAndAccount": expensesByCategoryAndAccount,
        "accountsByIncome": incomeAccountResults,
        "accountsByNetChange": netChangeAccountResults,
        "netChangeGroups": netChangeGroups,
        "accountsByBalanceChange": balanceChangeAccountResults,
        "balanceChangeGroups": balanceChangeGroups,
    }


def optionalTemplateValues(connection, accountId, description, categoryId, enteredAmount):
    requireLedger(connection)
    account = getAccount(connection, accountId, activeRequired=True) if accountId not in (None, "") else None
    if account and account["accountClass"] == "system":
        raise ValidationError("System Accounts cannot be used by transaction templates")
    description = requireText(description, "Description") if str(description or "").strip() else None
    category = getSelectableCategory(connection, categoryId) if categoryId not in (None, "") else None
    amountCents = parseMoneyCents(enteredAmount) if enteredAmount not in (None, "") else None
    if amountCents == 0:
        raise ValidationError("Template amount must be nonzero")
    return account, description, category, amountCents


def prepareTemplateValues(connection, name, accountId, description, categoryId, enteredAmount):
    requireLedger(connection)
    name = requireText(name, "Template name", field="name")
    return (name, *optionalTemplateValues(connection, accountId, description, categoryId, enteredAmount))


def createTemplate(connection, name, accountId, description, categoryId, enteredAmount, prefillAmount=True):
    values = prepareTemplateValues(connection, name, accountId, description, categoryId, enteredAmount)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        return insertTemplate(connection, *values, prefillAmount)


def insertTemplate(connection, name, account, description, category, amountCents, prefillAmount=True):
    if account is not None:
        getAccount(connection, account["id"], activeRequired=True)
    if category is not None:
        getSelectableCategory(connection, category["id"])
    try:
        cursor = connection.execute(
            """
            INSERT INTO transactionTemplates
                (name, accountId, description, categoryId, enteredAmountCents, prefillAmount)
            VALUES (?, ?, ?, ?, ?, ?) RETURNING id
            """,
            (name, account["id"] if account else None, description, category["id"] if category else None,
             amountCents, 1 if prefillAmount else 0),
        )
        return cursor.fetchone()["id"]
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
            raise ValidationError("That template name is already in use.", field="name") from error
        raise


def updateTemplate(connection, templateId, name, accountId, description, categoryId, enteredAmount, active=True, prefillAmount=True):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        writeTemplate(connection, templateId, name, accountId, description, categoryId, enteredAmount,
                      active, prefillAmount)


def writeTemplate(connection, templateId, name, accountId, description, categoryId, enteredAmount,
                  active, prefillAmount):
    requireLedger(connection)
    if not connection.execute("SELECT 1 FROM scopedtransactionTemplates WHERE id = ?", (templateId,)).fetchone():
        raise ValidationError("Template does not exist")
    name, account, description, category, amountCents = prepareTemplateValues(
        connection, name, accountId, description, categoryId, enteredAmount
    )
    if connection.execute(
        "SELECT 1 FROM scopedsinkingFundPlans WHERE templateId = ? AND active = 1", (templateId,)
    ).fetchone():
        remainsComplete = (
            active and description is not None and category is not None
            and category["reportingRole"] == "expense" and amountCents is not None and amountCents > 0
        )
        if not remainsComplete:
            raise ValidationError("Archive or remove the active Sinking Fund plan before making this template incomplete")
    if connection.execute(
        "SELECT 1 FROM scopedexpectedIncomePlans WHERE templateId = ? AND active = 1", (templateId,)
    ).fetchone():
        remainsComplete = (
            active and description is not None and category is not None
            and category["reportingRole"] == "income" and amountCents is not None and amountCents > 0
        )
        if not remainsComplete:
            raise ValidationError("Archive or remove the active expected income plan before making this template incomplete")
    try:
        connection.execute(
            """
            UPDATE transactionTemplates SET name = ?, accountId = ?, description = ?, categoryId = ?,
                enteredAmountCents = ?, active = ?, prefillAmount = ?
            WHERE ledgerId = currentLedgerId() AND id = ?
            """,
            (name, account["id"] if account else None, description, category["id"] if category else None,
             amountCents, 1 if active else 0, 1 if prefillAmount else 0, templateId),
        )
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
            raise ValidationError("That template name is already in use.", field="name") from error
        raise


def budgetTemplateEditVersion(template):
    fields = ("id", "name", "accountId", "description", "categoryId", "enteredAmountCents", "active", "prefillAmount")
    return hashlib.sha256(json.dumps([template[field] for field in fields]).encode()).hexdigest()


def saveBudgetPlanTemplate(connection, templateId, draft, linkedTemplateId=None):
    if draft is None:
        return recordIdentifier(connection, "transactionTemplates", templateId, "Template ID must be a UUID", optional=linkedTemplateId is None)
    if not isinstance(draft, dict):
        raise ValidationError("Enter valid template details.", field="templateId")
    if linkedTemplateId is not None and draft.get("linkedTemplateId") != linkedTemplateId:
        raise SubmissionConflict("This Budget item changed. Refresh Budget and reopen it.")
    for field in ("name", "description"):
        if not isinstance(draft.get(field), str) or not draft[field].strip():
            raise ValidationError("Template name is required" if field == "name" else "Description is required", field=field)
    if draft.get("categoryId") in (None, ""):
        raise ValidationError("Choose a template category.", field="categoryId")
    # A Budget amount must be positive even though an ordinary template may
    # represent a refund or an income reversal.
    parseMoneyCents(draft.get("amount"), positiveOnly=True, field="amount")
    if "prefillAmount" in draft and type(draft["prefillAmount"]) is not bool:
        raise ValidationError("Prefill Amount must be Boolean.", field="prefillAmount")
    values = tuple(draft.get(field) for field in ("name", "accountId", "description", "categoryId", "amount"))
    if templateId in (None, ""):
        return insertTemplate(connection, *prepareTemplateValues(connection, *values),
                              prefillAmount=draft.get("prefillAmount", True))
    templateId = recordIdentifier(connection, "transactionTemplates", templateId, "Template ID must be a UUID")
    template = connection.execute("SELECT * FROM scopedtransactionTemplates WHERE id = ?", (templateId,)).fetchone()
    if not template or draft.get("editVersion") != budgetTemplateEditVersion(template):
        raise SubmissionConflict("This template changed. Refresh Budget and reopen it.")
    writeTemplate(connection, templateId, *values, template["active"],
                  draft.get("prefillAmount", template["prefillAmount"]))
    return templateId


def deleteTemplate(connection, templateId):
    requireLedger(connection)
    existing = connection.execute(
        "SELECT name FROM scopedtransactionTemplates WHERE id = ?", (templateId,)
    ).fetchone()
    if not existing:
        raise ValidationError("Template does not exist")
    if connection.execute(
        "SELECT 1 FROM scopedsinkingFundPlans WHERE templateId = ? AND active = 1", (templateId,)
    ).fetchone():
        raise ValidationError("Archive or remove the active Sinking Fund plan before deleting this template")
    if connection.execute(
        "SELECT 1 FROM scopedexpectedIncomePlans WHERE templateId = ? AND active = 1", (templateId,)
    ).fetchone():
        raise ValidationError("Archive or remove the active expected income plan before deleting this template")
    with connection:
        connection.execute("DELETE FROM transactionTemplates WHERE ledgerId = currentLedgerId() AND (id = ?)", (templateId,))


def planningTemplateValues(connection, templateId, reportingRole):
    requireLedger(connection)
    templateId = recordIdentifier(connection, "transactionTemplates", templateId, "Template ID must be a UUID", optional=True)
    template = connection.execute(
        """SELECT tt.*, a.active AS accountActive, c.active AS categoryActive, c.reportingRole,
                  EXISTS(SELECT 1 FROM scopedcategories child WHERE child.parentCategoryId = c.id) AS hasChildren
           FROM scopedtransactionTemplates tt
           LEFT JOIN scopedaccounts a ON a.id = tt.accountId
           LEFT JOIN scopedcategories c ON c.id = tt.categoryId
           WHERE tt.id = ?""", (templateId,)
    ).fetchone()
    complete = bool(
        template and template["active"] and (template["accountId"] is None or template["accountActive"])
        and template["description"] and template["categoryId"] is not None
        and template["categoryActive"] and template["reportingRole"] == reportingRole
        and not template["hasChildren"] and template["enteredAmountCents"] is not None
        and template["enteredAmountCents"] > 0
    )
    return template, complete


def validateCompleteExpenseTemplate(connection, templateId):
    template, complete = planningTemplateValues(connection, templateId, "expense")
    if not template:
        raise ValidationError("Template does not exist")
    if not complete:
        raise ValidationError("Sinking Fund plans require a complete active Expense template with a positive amount")
    return template


def budgetPaychecksPerYear(rawValue):
    message = "Paychecks Per Year must be a positive whole number."
    try:
        value = int(rawValue)
    except (TypeError, ValueError) as error:
        raise ValidationError(message, field="paychecksPerYear") from error
    if isinstance(rawValue, bool) or str(rawValue).strip() != str(value) or value <= 0:
        raise ValidationError(message, field="paychecksPerYear")
    return value


def budgetSuggestionRounding(rawValue):
    if rawValue in (None, ""):
        return None
    return parseMoneyCents(rawValue, positiveOnly=True, field="suggestionRounding", label="Rounding increment")


def budgetSuggestionWindows(monthlyDays, quarterlyMonths, annualMonths):
    windows = (
        ("monthlySuggestionWindow", "Monthly Suggestion Window", "Days", monthlyDays),
        ("quarterlySuggestionWindow", "Quarterly Suggestion Window", "Months", quarterlyMonths),
        ("annualSuggestionWindow", "Annual Suggestion Window", "Months", annualMonths),
    )
    parsed = {}
    for field, label, unit, rawValue in windows:
        message = f"{label} must be a nonnegative whole number."
        try:
            value = int(rawValue)
        except (TypeError, ValueError) as error:
            raise ValidationError(message, field=field) from error
        if isinstance(rawValue, bool) or str(rawValue).strip() != str(value) or value < 0:
            raise ValidationError(message, field=field)
        parsed[field + unit] = value
    return parsed


def writeBudgetSettings(connection, settings):
    requireLedger(connection)
    with connection:
        connection.executemany(
            "INSERT INTO applicationSettings (key, value) VALUES (?, ?) ON CONFLICT(ledgerId, key) DO UPDATE SET value = excluded.value",
            [(key, str(value)) for key, value in settings.items() if value is not None],
        )
        if "suggestionRoundingCents" in settings and settings["suggestionRoundingCents"] is None:
            connection.execute("DELETE FROM applicationSettings WHERE ledgerId = currentLedgerId() AND key = 'suggestionRoundingCents'")


def setPaychecksPerYear(connection, rawValue):
    value = budgetPaychecksPerYear(rawValue)
    writeBudgetSettings(connection, {"paychecksPerYear": value})
    return value


def setSuggestionRounding(connection, rawValue):
    value = budgetSuggestionRounding(rawValue)
    writeBudgetSettings(connection, {"suggestionRoundingCents": value})
    return value


def setBudgetSuggestionWindows(connection, monthlyDays, quarterlyMonths, annualMonths):
    settings = budgetSuggestionWindows(monthlyDays, quarterlyMonths, annualMonths)
    writeBudgetSettings(connection, settings)
    return settings


def setBudgetSettings(connection, paychecksPerYear, rounding, monthlyDays, quarterlyMonths, annualMonths):
    settings = {
        "paychecksPerYear": budgetPaychecksPerYear(paychecksPerYear),
        "suggestionRoundingCents": budgetSuggestionRounding(rounding),
        **budgetSuggestionWindows(monthlyDays, quarterlyMonths, annualMonths),
    }
    writeBudgetSettings(connection, settings)
    return settings


def applicationSettingInteger(connection, key, defaultValue):
    requireLedger(connection)
    row = connection.execute("SELECT value FROM scopedapplicationSettings WHERE key = ?", (key,)).fetchone()
    return int(row["value"]) if row else defaultValue


def validateFlexibleCategory(connection, categoryId):
    category = categoryWithChildrenFlag(connection, categoryId)
    if not category or not category["active"] or category["reportingRole"] != "expense" or category["hasChildren"]:
        raise ValidationError("Flexible budgets require an active selectable Expense category")
    return category


def createFlexibleCategoryBudget(connection, categoryId, monthlyTarget):
    requireLedger(connection)
    category = validateFlexibleCategory(connection, categoryId)
    targetCents = parseMoneyCents(monthlyTarget, positiveOnly=True)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            validateFlexibleCategory(connection, categoryId)
            cursor = connection.execute(
                "INSERT INTO flexibleCategoryBudgets (categoryId, monthlyTargetCents) VALUES (?, ?) RETURNING id",
                (category["id"], targetCents),
            )
            return cursor.fetchone()["id"]
    except sqlite3.IntegrityError as error:
        raise ValidationError("A category may have only one active flexible budget") from error


def updateFlexibleCategoryBudget(connection, budgetId, categoryId, monthlyTarget, active=True):
    requireLedger(connection)
    if not connection.execute("SELECT 1 FROM scopedflexibleCategoryBudgets WHERE id = ?", (budgetId,)).fetchone():
        raise ValidationError("Flexible category budget does not exist")
    if active:
        validateFlexibleCategory(connection, categoryId)
    targetCents = parseMoneyCents(monthlyTarget, positiveOnly=True)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            getSelectableCategory(connection, categoryId, allowArchived=not active)
            if active:
                validateFlexibleCategory(connection, categoryId)
            connection.execute(
                "UPDATE flexibleCategoryBudgets SET categoryId = ?, monthlyTargetCents = ?, active = ? WHERE ledgerId = currentLedgerId() AND (id = ?)",
                (categoryId, targetCents, 1 if active else 0, budgetId),
            )
    except sqlite3.IntegrityError as error:
        raise ValidationError("A category may have only one active flexible budget") from error


def deleteFlexibleCategoryBudget(connection, budgetId):
    requireLedger(connection)
    with connection:
        cursor = connection.execute("DELETE FROM flexibleCategoryBudgets WHERE ledgerId = currentLedgerId() AND (id = ?)", (budgetId,))
    if cursor.rowcount != 1:
        raise ValidationError("Flexible category budget does not exist")


def validateCompleteIncomeTemplate(connection, templateId):
    template, complete = planningTemplateValues(connection, templateId, "income")
    if not complete:
        raise ValidationError("Expected income plans require a complete active Income template with a positive amount")
    return template


def createExpectedIncomePlan(connection, templateId, expectedDate, *, templateDraft=None):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        requireLedger(connection)
        validateDate(expectedDate, field="expectedDate")
        templateId = saveBudgetPlanTemplate(connection, templateId, templateDraft)
        validateCompleteIncomeTemplate(connection, templateId)
        cursor = connection.execute(
            "INSERT INTO expectedIncomePlans (templateId, expectedDate) VALUES (?, ?) RETURNING id",
            (templateId, expectedDate),
        )
        return cursor.fetchone()["id"]


def updateExpectedIncomePlan(connection, planId, templateId, expectedDate, active=True, *, templateDraft=None):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        requireLedger(connection)
        plan = connection.execute("SELECT templateId FROM scopedexpectedIncomePlans WHERE id = ?", (planId,)).fetchone()
        if not plan:
            raise ValidationError("Expected income plan does not exist")
        validateDate(expectedDate, field="expectedDate")
        templateId = saveBudgetPlanTemplate(connection, templateId, templateDraft, plan["templateId"])
        if active or templateDraft is not None:
            validateCompleteIncomeTemplate(connection, templateId)
        connection.execute(
            "UPDATE expectedIncomePlans SET templateId = ?, expectedDate = ?, active = ? WHERE ledgerId = currentLedgerId() AND id = ?",
            (templateId, expectedDate, 1 if active else 0, planId),
        )


def deleteExpectedIncomePlan(connection, planId):
    requireLedger(connection)
    with connection:
        cursor = connection.execute("DELETE FROM expectedIncomePlans WHERE ledgerId = currentLedgerId() AND (id = ?)", (planId,))
    if cursor.rowcount != 1:
        raise ValidationError("Expected income plan does not exist")


def validateCreditPaymentAccount(connection, accountId):
    requireLedger(connection)
    account = getAccount(connection, accountId, activeRequired=True)
    if account["accountClass"] != "credit" or account["accountSubtype"] not in {"Credit Card", "Personal Loan"}:
        raise ValidationError("Planned payments require an active Credit Card or Personal Loan")
    return account


def createPlannedCreditPayment(connection, expectedDate, accountId, description, amount):
    requireLedger(connection)
    validateDate(expectedDate)
    account = validateCreditPaymentAccount(connection, accountId)
    description = requireText(description, "Description")
    amountCents = parseMoneyCents(amount, positiveOnly=True)
    with connection:
        cursor = connection.execute(
            "INSERT INTO plannedCreditPayments (expectedDate, accountId, description, amountCents) VALUES (?, ?, ?, ?) RETURNING id",
            (expectedDate, account["id"], description, amountCents),
        )
        return cursor.fetchone()["id"]


def updatePlannedCreditPayment(connection, planId, expectedDate, accountId, description, amount, active=True):
    requireLedger(connection)
    if not connection.execute("SELECT 1 FROM scopedplannedCreditPayments WHERE id = ?", (planId,)).fetchone():
        raise ValidationError("Planned credit payment does not exist")
    validateDate(expectedDate)
    accountId = accountIdentifier(connection, accountId)
    if active:
        validateCreditPaymentAccount(connection, accountId)
    description = requireText(description, "Description")
    amountCents = parseMoneyCents(amount, positiveOnly=True)
    with connection:
        connection.execute(
            "UPDATE plannedCreditPayments SET expectedDate = ?, accountId = ?, description = ?, amountCents = ?, active = ? WHERE ledgerId = currentLedgerId() AND (id = ?)",
            (expectedDate, accountId, description, amountCents, 1 if active else 0, planId),
        )


def deletePlannedCreditPayment(connection, planId):
    requireLedger(connection)
    with connection:
        cursor = connection.execute("DELETE FROM plannedCreditPayments WHERE ledgerId = currentLedgerId() AND (id = ?)", (planId,))
    if cursor.rowcount != 1:
        raise ValidationError("Planned credit payment does not exist")


def addSimulatorGoalAllocation(connection):
    definition = connection.execute("SELECT sql FROM sqlite_schema WHERE name = 'simulatorRows'").fetchone()[0]
    definition = definition[definition.index("("):]
    for old, new in (
        ("'transfer', 'buffer'", "'transfer', 'buffer', 'goalAllocation'"),
        ("amountCents > 0", "(amountCents > 0 OR (rowType = 'goalAllocation' AND amountCents < 0))"),
        ("label TEXT,", """label TEXT,
            goalId TEXT REFERENCES savingsGoals(id) ON DELETE SET NULL,
            executedAllocationCents INTEGER CHECK (
                (executedAllocationCents IS NULL AND (rowType != 'goalAllocation' OR executed = 0)) OR
                (rowType = 'goalAllocation' AND executed = 1 AND typeof(executedAllocationCents) = 'integer' AND executedAllocationCents != 0)),"""),
    ):
        if definition.count(old) != 1:
            raise RuntimeError("Unexpected Simulator row schema")
        definition = definition.replace(old, new)
    definition = definition.rstrip().removesuffix(")") + ", FOREIGN KEY (ledgerId, goalId) REFERENCES savingsGoals(ledgerId, id))"
    objects = connection.execute("""SELECT name, sql FROM sqlite_schema WHERE sql IS NOT NULL AND
        ((tbl_name = 'simulatorRows' AND type IN ('index', 'trigger')) OR name = 'simulatorTransactionUnlink')
        ORDER BY rowid""").fetchall()
    columns = ", ".join(row["name"] for row in connection.execute("PRAGMA table_info(simulatorRows)"))
    connection.execute("DROP VIEW IF EXISTS temp.scopedsimulatorRows")
    connection.execute("DROP TRIGGER IF EXISTS simulatorTransactionUnlink")
    connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS savingsGoalsLedgerId ON savingsGoals(ledgerId, id)")
    connection.execute("CREATE TABLE simulatorRowsNext " + definition)
    connection.execute(f"INSERT INTO simulatorRowsNext (rowid, {columns}) SELECT rowid, {columns} FROM simulatorRows")
    connection.execute("DROP TABLE simulatorRows")
    connection.execute("ALTER TABLE simulatorRowsNext RENAME TO simulatorRows")
    for row in objects:
        connection.execute(row["sql"])


def createSimulatorPlan(connection, name, planDate, duplicatePlanId=None):
    requireLedger(connection)
    name = requireText(name, "Plan Name")
    validateDate(planDate)
    with connection:
        cursor = connection.execute(
            "INSERT INTO simulatorPlans (name, planDate) VALUES (?, ?) RETURNING id", (name, planDate)
        )
        planId = cursor.fetchone()["id"]
        if duplicatePlanId is not None:
            if not connection.execute("SELECT 1 FROM scopedsimulatorPlans WHERE id = ?", (duplicatePlanId,)).fetchone():
                raise ValidationError("Source plan does not exist")
            connection.execute(
                """INSERT INTO simulatorRows
                   (planId, rowType, rowOrder, fromAccountId, toAccountId, categoryId, label, amountCents, amountMode, executed, executedTransactionId, selectedTemplateId, goalId)
                   SELECT ?, rowType, rowOrder, fromAccountId, toAccountId, categoryId, label, amountCents, amountMode, 0, NULL, selectedTemplateId, goalId
                   FROM scopedsimulatorRows WHERE planId = ? ORDER BY rowOrder, id""",
                (planId, duplicatePlanId),
            )
    return planId


def updateSimulatorPlan(connection, planId, name, planDate):
    requireLedger(connection)
    name = requireText(name, "Plan Name")
    validateDate(planDate)
    with connection:
        cursor = connection.execute(
            "UPDATE simulatorPlans SET name = ?, planDate = ? WHERE ledgerId = currentLedgerId() AND (id = ?)",
            (name, planDate, planId),
        )
    if cursor.rowcount != 1:
        raise ValidationError("Plan does not exist")


def deleteSimulatorPlan(connection, planId):
    requireLedger(connection)
    with connection:
        cursor = connection.execute("DELETE FROM simulatorPlans WHERE ledgerId = currentLedgerId() AND (id = ?)", (planId,))
    if cursor.rowcount != 1:
        raise ValidationError("Plan does not exist")


def saveSimulatorRow(connection, planId, rowId, rowType, fromAccountId=None, toAccountId=None,
                     categoryId=None, label=None, amount=None, *, selectedTemplateId=None, goalId=None):
    requireLedger(connection)
    fromAccountId = accountIdentifier(connection, fromAccountId, "Selected account or category does not exist", optional=True)
    toAccountId = accountIdentifier(connection, toAccountId, "Selected account or category does not exist", optional=True)
    categoryId = categoryIdentifier(connection, categoryId, "Selected account or category does not exist", optional=True)
    if rowType not in {"live", "income", "spend", "transfer", "payoff", "buffer", "goalAllocation"}:
        raise ValidationError("Type is required")
    payoffMode = rowType == "payoff"
    storedRowType = "transfer" if payoffMode else rowType
    if not connection.execute("SELECT 1 FROM scopedsimulatorPlans WHERE id = ?", (planId,)).fetchone():
        raise ValidationError("Plan does not exist")
    existing = None
    if rowId is not None:
        existing = connection.execute(
            "SELECT * FROM scopedsimulatorRows WHERE id = ? AND planId = ?", (rowId, planId)
        ).fetchone()
        if not existing:
            raise ValidationError("Worksheet row does not exist")
        if existing["executed"]:
            raise ValidationError("Executed rows are read-only")
    fromId = toId = category = rowLabel = amountCents = None
    if storedRowType != "goalAllocation":
        goalId = None
    if storedRowType == "goalAllocation":
        goalId = readSavingsGoal(connection, goalId)["id"]
        amountCents = parseMoneyCents(amount)
        if not amountCents:
            raise ValidationError("Enter a nonzero goal allocation.")
    elif storedRowType == "live":
        account = getAccount(connection, fromAccountId, activeRequired=existing is None or fromAccountId != existing["fromAccountId"])
        if account["accountClass"] != "cash":
            raise ValidationError("Live balance requires a Cash account")
        duplicate = connection.execute(
            "SELECT 1 FROM scopedsimulatorRows WHERE planId = ? AND rowType = 'live' AND fromAccountId = ? AND id != ?",
            (planId, account["id"], rowId or -1),
        ).fetchone()
        if duplicate:
            raise ValidationError("That Cash account already has a Live balance row")
        fromId = account["id"]
    else:
        rowLabel = "Buffer" if rowType == "buffer" and not str(label or "").strip() else requireText(label, "Label")
        amountCents = None if payoffMode else parseMoneyCents(amount, positiveOnly=True)
        if storedRowType == "income":
            account = getAccount(connection, toAccountId, activeRequired=existing is None or toAccountId != existing["toAccountId"])
            if account["accountClass"] == "system":
                raise ValidationError("External is available only on Simulator Transfer rows")
            toId = account["id"]
        elif storedRowType == "buffer":
            account = getAccount(connection, fromAccountId, activeRequired=True)
            if account["accountClass"] != "cash":
                raise ValidationError("Buffer requires an active Cash account")
            fromId = account["id"]
        elif storedRowType == "spend":
            account = getAccount(connection, fromAccountId, activeRequired=existing is None or fromAccountId != existing["fromAccountId"])
            if account["accountClass"] == "system":
                raise ValidationError("External is available only on Simulator Transfer rows")
            fromId = account["id"]
        else:
            fromAccount = getAccount(connection, fromAccountId, activeRequired=existing is None or fromAccountId != existing["fromAccountId"])
            toAccount = getAccount(connection, toAccountId, activeRequired=existing is None or toAccountId != existing["toAccountId"])
            fromId, toId = fromAccount["id"], toAccount["id"]
            if fromId == toId:
                raise ValidationError("From and To accounts must differ")
            if payoffMode:
                if fromAccount["accountClass"] != "cash" or toAccount["accountClass"] != "credit":
                    raise ValidationError("Payoff requires a Cash source and Credit destination")
                duplicatePayoff = connection.execute(
                    "SELECT 1 FROM scopedsimulatorRows WHERE planId = ? AND amountMode = 'payoff' AND toAccountId = ? AND id != ?",
                    (planId, toId, rowId or -1),
                ).fetchone()
                if duplicatePayoff:
                    raise ValidationError("A Credit account may have only one Payoff row per plan")
        if storedRowType in {"income", "spend"} and categoryId not in (None, ""):
            selectedCategory = getSelectableCategory(
                connection, categoryId,
                allowArchived=existing is not None and categoryId == existing["categoryId"],
            )
            requiredRole = "income" if storedRowType == "income" else "expense"
            if selectedCategory["reportingRole"] != requiredRole:
                raise ValidationError(f"{storedRowType.title()} requires a compatible category")
            category = selectedCategory["id"]
    with connection:
        templateId = recordIdentifier(connection, "transactionTemplates", selectedTemplateId, "Choose a valid Simulator template.", optional=True)
        if templateId is not None:
            if storedRowType not in {"income", "spend"}:
                raise ValidationError("Only Income and Spend rows can keep a template selection.")
            connection.execute("BEGIN IMMEDIATE")
            template = connection.execute(
                """SELECT t.active, c.reportingRole FROM scopedtransactionTemplates t
                   LEFT JOIN scopedcategories c ON c.id = t.categoryId WHERE t.id = ?""",
                (templateId,),
            ).fetchone()
            retainingSelection = existing and existing["selectedTemplateId"] == templateId and existing["rowType"] == storedRowType
            requiredRole = "income" if storedRowType == "income" else "expense"
            if not template or (not retainingSelection and (not template["active"] or template["reportingRole"] not in (None, requiredRole))):
                raise ValidationError("Choose an active template compatible with this Simulator row.")
        if existing:
            connection.execute(
                """UPDATE simulatorRows SET rowType=?, fromAccountId=?, toAccountId=?, categoryId=?, label=?, amountCents=?, amountMode=?, selectedTemplateId=?, goalId=?
                   WHERE ledgerId = currentLedgerId() AND (id=? AND planId=?)""",
                (storedRowType, fromId, toId, category, rowLabel, amountCents, "payoff" if payoffMode else "fixed", templateId, goalId, rowId, planId),
            )
            return rowId
        nextOrder = connection.execute(
            "SELECT COALESCE(MAX(rowOrder), 0) + 1 FROM scopedsimulatorRows WHERE planId = ?", (planId,)
        ).fetchone()[0]
        cursor = connection.execute(
            """INSERT INTO simulatorRows
               (planId,rowType,rowOrder,fromAccountId,toAccountId,categoryId,label,amountCents,amountMode,selectedTemplateId,goalId)
               VALUES (?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
            (planId, storedRowType, nextOrder, fromId, toId, category, rowLabel, amountCents, "payoff" if payoffMode else "fixed", templateId, goalId),
        )
        return cursor.fetchone()["id"]


def deleteSimulatorRow(connection, planId, rowId):
    requireLedger(connection)
    with connection:
        cursor = connection.execute(
            "DELETE FROM simulatorRows WHERE ledgerId = currentLedgerId() AND (id = ? AND planId = ?)", (rowId, planId)
        )
    if cursor.rowcount != 1:
        raise ValidationError("Worksheet row does not exist")


def deleteExecutedSimulatorRows(connection, planId, expectedCount):
    requireLedger(connection)
    try:
        expectedCount = int(expectedCount)
    except (TypeError, ValueError) as error:
        raise ValidationError("Executed-row count is required") from error
    if expectedCount < 1:
        raise ValidationError("Executed-row count is invalid")
    with connection:
        plan = connection.execute(
            "SELECT name FROM scopedsimulatorPlans WHERE id = ?", (planId,)
        ).fetchone()
        if not plan:
            raise ValidationError("Plan does not exist")
        executedCount = connection.execute(
            """SELECT COUNT(*) FROM scopedsimulatorRows
               WHERE planId = ? AND executed = 1
                 AND rowType NOT IN ('live', 'buffer')""",
            (planId,),
        ).fetchone()[0]
        if executedCount == 0:
            raise ValidationError("Plan has no executed financial rows")
        if executedCount != expectedCount:
            raise ValidationError("Executed rows changed; review the plan and try again")
        cursor = connection.execute(
            """DELETE FROM simulatorRows
               WHERE ledgerId = currentLedgerId() AND (planId = ? AND executed = 1
                 AND rowType NOT IN ('live', 'buffer'))""",
            (planId,),
        )
        if cursor.rowcount != executedCount:
            raise sqlite3.IntegrityError("Executed Simulator row set changed during deletion")
    return plan["name"], executedCount


def setSimulatorRowExecuted(connection, planId, rowId, executed):
    requireLedger(connection)
    row = connection.execute(
        "SELECT rowType, executedTransactionId FROM scopedsimulatorRows WHERE id = ? AND planId = ?",
        (rowId, planId),
    ).fetchone()
    if not row:
        raise ValidationError("Worksheet row does not exist")
    if row["rowType"] in {"live", "buffer"}:
        raise ValidationError("Planning-only rows do not have execution state")
    if row["rowType"] == "goalAllocation":
        raise ValidationError("Apply the allocation to mark this row Executed.")
    if not executed and row["executedTransactionId"] is not None:
        raise ValidationError("Delete the linked ledger event before returning this row to Planned")
    with connection:
        connection.execute(
            "UPDATE simulatorRows SET executed = ? WHERE ledgerId = currentLedgerId() AND (id = ? AND planId = ?)",
            (1 if executed else 0, rowId, planId),
        )


def recordSimulatorTransaction(connection, planId, rowId, accountId, transactionDate,
                               description, categoryId, enteredAmount, pinned=False, *, goalChoice=None):
    requireLedger(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM scopedsimulatorRows WHERE id = ? AND planId = ?", (rowId, planId)
        ).fetchone()
        if not row or row["rowType"] not in {"income", "spend"} or row["executed"]:
            raise ValidationError("Planned Income or Spend row does not exist")
        transactionValues = prepareTransaction(
            connection, accountId, transactionDate, description, categoryId, enteredAmount, pinned
        )
        transactionId = postTransaction(connection, transactionValues, goalChoice)
        connection.execute(
            "UPDATE simulatorRows SET executed=1, executedTransactionId=? WHERE ledgerId = currentLedgerId() AND (id=? AND planId=?)",
            (transactionId, rowId, planId),
        )
        return transactionId


def recordSimulatorTransfer(connection, planId, rowId, transactionDate, fromAccountId,
                            toAccountId, enteredAmount, description, *, fromGoalChoice=None, toGoalChoice=None):
    requireLedger(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM scopedsimulatorRows WHERE id = ? AND planId = ?", (rowId, planId)
        ).fetchone()
        if not row or row["rowType"] != "transfer" or row["executed"]:
            raise ValidationError("Planned Transfer, Payment, or Payoff row does not exist")
        values = prepareRevisedTransfer(connection, transactionDate, fromAccountId, toAccountId, enteredAmount, description)
        fromId, toId, _, description, amountCents = values
        getAccount(connection, fromId, activeRequired=True)
        getAccount(connection, toId, activeRequired=True)
        transferId, sourceTransactionId = postTransfer(connection, values, fromGoalChoice, toGoalChoice)
        if row["amountMode"] == "payoff":
            connection.execute(
                """UPDATE simulatorRows SET rowType='transfer', amountMode='fixed',
                   fromAccountId=?, toAccountId=?, label=?, amountCents=?, executed=1,
                   executedTransactionId=? WHERE ledgerId = currentLedgerId() AND (id=? AND planId=?)""",
                (fromId, toId, description, amountCents,
                 sourceTransactionId, rowId, planId),
            )
        else:
            connection.execute(
                "UPDATE simulatorRows SET executed=1, executedTransactionId=? WHERE ledgerId = currentLedgerId() AND (id=? AND planId=?)",
                (sourceTransactionId, rowId, planId),
            )
    return transferId, sourceTransactionId


def projectedSavingsGoals(goals, allocationByGoal):
    projectedGoals = defaultdict(list)
    for goal in goals:
        projected = goal["savedCents"] + allocationByGoal[goal["id"]]
        target = goal["targetCents"]
        projectedGoals[goal["accountId"]].append({
            "id": goal["id"], "name": goal["name"], "projectedSavedCents": projected, "targetCents": target,
            "outsideLimits": projected < 0 or (target is not None and projected > target),
        })
    return projectedGoals


def simulatorWorkspace(connection, requestedPlanId=None, repairMissingLinks=True):
    requireLedger(connection)
    reimbursementSetting = connection.execute(
        """SELECT c.id FROM scopedapplicationSettings s JOIN scopedcategories c ON c.id=s.value
           WHERE s.key='reimbursementCategoryId' AND c.active=1 AND c.reportingRole='income'
             AND c.parentCategoryId IS NULL
             AND NOT EXISTS (SELECT 1 FROM scopedcategories child WHERE child.parentCategoryId=c.id)"""
    ).fetchone()
    reimbursementCategoryId = reimbursementSetting["id"] if reimbursementSetting else None
    plans = [dict(row) for row in connection.execute(
        "SELECT * FROM simulatorPlans WHERE ledgerId = currentLedgerId() ORDER BY planDate, rowid"
    )]
    if not plans:
        return {"plans": [], "plan": None, "reimbursementCategoryId": reimbursementCategoryId}
    selected = next((plan for plan in plans if plan["id"] == requestedPlanId), plans[0])
    if repairMissingLinks:
        with connection:
            connection.execute(
                """UPDATE simulatorRows SET executed=0, executedTransactionId=NULL
                   WHERE ledgerId = currentLedgerId() AND (planId=? AND executedTransactionId IS NOT NULL
                     AND NOT EXISTS (SELECT 1 FROM scopedtransactions t WHERE t.id=simulatorRows.executedTransactionId))""",
                (selected["id"],),
            )
    rows = [dict(row) for row in connection.execute(
        """SELECT r.*, fa.name fromAccountName, fa.active fromAccountActive, fa.accountClass fromAccountClass,
                  fa.accountSubtype fromAccountSubtype, ta.name toAccountName, ta.active toAccountActive,
                  ta.accountClass toAccountClass, ta.accountSubtype toAccountSubtype,
                  c.name categoryName, c.active categoryActive, c.reportingRole categoryRole
           FROM scopedsimulatorRows r LEFT JOIN scopedaccounts fa ON fa.id=r.fromAccountId
           LEFT JOIN scopedaccounts ta ON ta.id=r.toAccountId LEFT JOIN scopedcategories c ON c.id=r.categoryId
           WHERE r.planId=?
           ORDER BY CASE WHEN amountMode = 'payoff' THEN 5
                         ELSE CASE rowType WHEN 'live' THEN 1 WHEN 'income' THEN 2 WHEN 'spend' THEN 3
                                           WHEN 'transfer' THEN 4 WHEN 'goalAllocation' THEN 6 WHEN 'buffer' THEN 7 END
                    END, rowOrder, id""",
        (selected["id"],),
    )]
    if not repairMissingLinks:
        for row in rows:
            if row["executedTransactionId"] is not None and not connection.execute(
                "SELECT 1 FROM scopedtransactions WHERE id = ?", (row["executedTransactionId"],)
            ).fetchone():
                row["executedTransactionId"] = None
                row["executed"] = 0
    balanceRows = connection.execute(
        """SELECT a.id, a.name, a.accountClass, a.accountSubtype, a.active, a.creditLimitCents,
                  a.minimumBalanceCents, a.minimumCautionPercent,
                  a.balanceOffsetCents + COALESCE(SUM(t.amountCents),0) balanceCents
           FROM scopedaccounts a LEFT JOIN scopedtransactions t ON t.accountId=a.id GROUP BY a.id"""
    ).fetchall()
    balances = {row["id"]: dict(row) for row in balanceRows}
    savingsGoals = savingsGoalsSummary(connection, accounts=balanceRows)
    goalsById = {goal["id"]: goal for goal in savingsGoals["goals"]}
    allocationByGoal = defaultdict(int)
    accountOrder = []
    changes = defaultdict(int)
    bufferCentsByAccount = defaultdict(int)
    liveAccountIds = {
        row["fromAccountId"] for row in rows
        if row["rowType"] == "live" and row["fromAccountId"]
        and balances[row["fromAccountId"]]["accountClass"] == "cash"
    }
    liveTotal = incomeTotal = spendingTotal = paymentAndCashTransferTotal = 0
    for row in rows:
        if row["amountMode"] == "payoff":
            row["rowType"] = "payoff"
        if row["executedTransactionId"] is not None:
            linked = connection.execute(
                """SELECT t.*, c.reportingRole categoryRole
                   FROM scopedtransactions t LEFT JOIN scopedcategories c ON c.id=t.categoryId WHERE t.id=?""",
                (row["executedTransactionId"],),
            ).fetchone()
            if linked:
                row["linkedTransferId"] = linked["transferId"]
                row["linkedDate"] = linked["date"]
                row["label"] = linked["description"]
                if linked["transferId"]:
                    pair = connection.execute(
                        "SELECT * FROM scopedtransactions WHERE transferId=? ORDER BY amountCents",
                        (linked["transferId"],),
                    ).fetchall()
                    if validTransferRows(pair):
                        row["fromAccountId"], row["toAccountId"] = pair[0]["accountId"], pair[1]["accountId"]
                        row["amountCents"] = -pair[0]["amountCents"]
                else:
                    row["amountCents"] = linked["amountCents"] if linked["categoryRole"] == "income" else -linked["amountCents"]
                    if row["rowType"] == "income":
                        row["toAccountId"] = linked["accountId"]
                    else:
                        row["fromAccountId"] = linked["accountId"]
                    row["categoryId"] = linked["categoryId"]
        amount = row["amountCents"] or 0
        if row["rowType"] == "goalAllocation":
            goal = goalsById.get(row["goalId"])
            row["goalUnavailable"] = goal is None
            row["label"] = goal["name"] if goal else "Goal unavailable"
            row["goalAccountName"] = goal["accountName"] if goal else None
            row["effectiveAmountCents"] = row["executedAllocationCents"] if row["executed"] else amount
            row["amountValue"] = moneyInputValue(row["effectiveAmountCents"])
            if goal:
                if not row["executed"]:
                    allocationByGoal[goal["id"]] += amount
                if goal["accountId"] not in accountOrder:
                    accountOrder.append(goal["accountId"])
            continue
        row["effectiveAmountCents"] = amount
        if row["executed"]:
            continue
        ids = [row["fromAccountId"], row["toAccountId"]]
        for accountId in ids:
            if accountId and accountId not in accountOrder:
                accountOrder.append(accountId)
        if row["rowType"] == "live":
            if balances[row["fromAccountId"]]["accountClass"] == "cash":
                liveTotal += balances[row["fromAccountId"]]["balanceCents"]
        elif row["rowType"] == "income":
            incomeTotal += amount
            changes[row["toAccountId"]] += amount
        elif row["rowType"] == "spend":
            spendingTotal += amount
            changes[row["fromAccountId"]] -= amount
        elif row["rowType"] == "buffer":
            # A Buffer is an allocation margin, not money projected to leave its Cash account.
            spendingTotal += amount
            bufferCentsByAccount[row["fromAccountId"]] += amount
        elif row["rowType"] == "transfer":
            fromIsLiveCash = row["fromAccountId"] in liveAccountIds
            toIsLiveCash = row["toAccountId"] in liveAccountIds
            transferClasses = {balances[accountId]["accountClass"] for accountId in (row["fromAccountId"], row["toAccountId"])}
            if transferClasses <= {"cash", "system"}:
                # Cash and External transfers change allocation only when crossing
                # the selected Live Balance pool; External is always outside it.
                if fromIsLiveCash and not toIsLiveCash:
                    paymentAndCashTransferTotal += amount
                elif toIsLiveCash and not fromIsLiveCash:
                    paymentAndCashTransferTotal -= amount
            else:
                paymentAndCashTransferTotal += amount
            changes[row["fromAccountId"]] -= amount
            changes[row["toAccountId"]] += amount
    # A payoff is derived after every fixed planned change, so it reaches zero
    # without making worksheet row order financially meaningful.
    for row in rows:
        if row["rowType"] != "payoff" or row["executed"]:
            continue
        destinationId = row["toAccountId"]
        projectedBeforePayoff = balances[destinationId]["balanceCents"] + changes[destinationId]
        payoffAmount = max(0, -projectedBeforePayoff)
        row["effectiveAmountCents"] = payoffAmount
        paymentAndCashTransferTotal += payoffAmount
        changes[row["fromAccountId"]] -= payoffAmount
        changes[destinationId] += payoffAmount
    projectedGoals = projectedSavingsGoals(savingsGoals["goals"], allocationByGoal)
    savingsGoalsCents = sum(goal["projectedSavedCents"] for accountId in liveAccountIds
                           for goal in projectedGoals.get(accountId, ()))
    results = []
    groupedAccountOrder = sorted(
        accountOrder,
        key=lambda accountId: (
            0 if balances[accountId]["accountClass"] == "cash" else 1,
            balances[accountId]["name"].lower(),
            accountId,
        ),
    )
    preferences = ledgerPreferences(connection)
    for accountId in groupedAccountOrder:
        account = balances[accountId]
        change = changes[accountId]
        if account["accountClass"] == "system":
            continue
        projectedBalanceCents = account["balanceCents"] + change
        result = {
            **account,
            "plannedChangeCents": change,
            "displayPlannedChangeCents": -change if account["accountClass"] == "credit" else change,
            "projectedBalanceCents": projectedBalanceCents,
            "bufferCents": bufferCentsByAccount[accountId],
        }
        if accountId in projectedGoals:
            result["projectedGoals"] = projectedGoals[accountId]
            result["projectedUnassignedCents"] = projectedBalanceCents - sum(
                goal["projectedSavedCents"] for goal in result["projectedGoals"]
            )
        result["minimumStatus"] = minimumStatus(account["minimumBalanceCents"], account["minimumCautionPercent"], projectedBalanceCents, preferences)
        if account["accountClass"] == "credit" and account["accountSubtype"] == "Credit Card" and account["creditLimitCents"]:
            owedCents = max(0, -projectedBalanceCents)
            result["projectedUtilization"] = utilizationStatus(
                owedCents, account["creditLimitCents"], f"{account['name']} projected utilization", preferences
            )
        else:
            result["projectedUtilization"] = None
        results.append(result)
    selected["rows"] = rows
    selected["results"] = results
    selected["totals"] = {"startingCashCents": liveTotal, "plannedIncomeCents": incomeTotal, "plannedSpendingCents": spendingTotal,
                          "transfersPaymentsCents": paymentAndCashTransferTotal,
                          "savingsGoalsCents": savingsGoalsCents,
                          "unallocatedMoneyCents": liveTotal + incomeTotal - spendingTotal - paymentAndCashTransferTotal - savingsGoalsCents}
    return {"plans": plans, "plan": selected, "reimbursementCategoryId": reimbursementCategoryId, "savingsGoals": savingsGoals}


def validateSinkingFundFrequency(connection, frequency, *, active, creating):
    if not isinstance(frequency, str) or frequency not in {"monthly", "quarterly", "yearly"}:
        raise ValidationError("Frequency must be Monthly, Quarterly, or Yearly", field="frequency")
    if active and frequency != "monthly" and not connection.execute("SELECT 1 FROM scopedapplicationSettings WHERE key = 'paychecksPerYear'").fetchone():
        action = "creating" if creating else "activating"
        raise ValidationError(f"Set Paychecks Per Year before {action} a Sinking Fund plan", field="frequency")


def createSinkingFundPlan(connection, templateId, frequency, expectedDate, *, templateDraft=None):
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            requireLedger(connection)
            validateSinkingFundFrequency(connection, frequency, active=True, creating=True)
            validateDate(expectedDate, field="expectedDate")
            templateId = saveBudgetPlanTemplate(connection, templateId, templateDraft)
            validateCompleteExpenseTemplate(connection, templateId)
            cursor = connection.execute(
                "INSERT INTO sinkingFundPlans (templateId, frequency, expectedDate) VALUES (?, ?, ?) RETURNING id",
                (templateId, frequency, expectedDate),
            )
            return cursor.fetchone()["id"]
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
            raise ValidationError("A template may have only one active Sinking Fund plan", field="templateId") from error
        raise


def simulatorTransferMapping(rows):
    if not validTransferRows(rows) or not all(row["accountActive"] for row in rows):
        raise ValidationError("This transfer cannot be sent to Simulator")
    fromRow, toRow = sorted(rows, key=lambda item: item["amountCents"])
    return {
        "rowType": "transfer", "rowTypeLabel": "Planned Transfer",
        "fromAccountId": fromRow["accountId"], "fromAccountName": fromRow["accountName"],
        "toAccountId": toRow["accountId"], "toAccountName": toRow["accountName"],
        "categoryId": None, "label": fromRow["description"],
        "amountCents": -fromRow["amountCents"],
    }


def simulatorTransactionMapping(row):
    if (not row or row["transferId"] or not row["categoryId"] or not row["accountActive"]
            or not row["categoryActive"] or row["hasChildren"]):
        raise ValidationError("This transaction cannot be sent to Simulator")
    amountCents = row["amountCents"] if row["categoryRole"] == "income" else -row["amountCents"]
    if amountCents <= 0:
        raise ValidationError("Refunds and negative corrections cannot be sent to Simulator")
    income = row["categoryRole"] == "income"
    return {
        "rowType": "income" if income else "spend",
        "rowTypeLabel": "Planned Income" if income else "Planned Spend",
        "fromAccountId": None if income else row["accountId"],
        "toAccountId": row["accountId"] if income else None,
        "accountName": row["accountName"], "categoryId": row["categoryId"],
        "categoryName": row["categoryName"], "label": row["description"],
        "amountCents": amountCents,
    }


def simulatorLedgerMapping(connection, transactionId=None, transferId=None):
    """Return an eligible ledger event as existing Simulator row values."""
    requireLedger(connection)
    if bool(transactionId) == bool(transferId):
        raise ValidationError("Select one ledger event to send")
    if transferId:
        rows = connection.execute(
            """SELECT t.*, a.name AS accountName, a.active AS accountActive
               FROM scopedtransactions t JOIN scopedaccounts a ON a.id = t.accountId
               WHERE t.transferId = ? ORDER BY t.amountCents""", (transferId,)
        ).fetchall()
        return simulatorTransferMapping(rows)
    row = connection.execute(
        """SELECT t.*, a.name AS accountName, a.active AS accountActive,
                  c.name AS categoryName, c.active AS categoryActive,
                  c.reportingRole AS categoryRole,
                  EXISTS(SELECT 1 FROM scopedcategories child WHERE child.parentCategoryId = c.id) AS hasChildren
           FROM scopedtransactions t JOIN scopedaccounts a ON a.id = t.accountId
           LEFT JOIN scopedcategories c ON c.id = t.categoryId WHERE t.id = ?""", (transactionId,)
    ).fetchone()
    return simulatorTransactionMapping(row)


def sendLedgerEventToSimulator(connection, planId, transactionId=None, transferId=None):
    requireLedger(connection)
    mapping = simulatorLedgerMapping(connection, transactionId, transferId)
    rowId = saveSimulatorRow(
        connection, planId, None, mapping["rowType"], mapping["fromAccountId"],
        mapping["toAccountId"], mapping["categoryId"], mapping["label"],
        f"{mapping['amountCents'] // 100}.{mapping['amountCents'] % 100:02d}",
    )
    plan = connection.execute("SELECT name FROM scopedsimulatorPlans WHERE id = ?", (planId,)).fetchone()
    return rowId, plan["name"]


def updateSinkingFundPlan(connection, planId, templateId, frequency, expectedDate, active=True, *, templateDraft=None):
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            requireLedger(connection)
            plan = connection.execute("SELECT templateId FROM scopedsinkingFundPlans WHERE id = ?", (planId,)).fetchone()
            if not plan:
                raise ValidationError("Sinking Fund plan does not exist")
            validateSinkingFundFrequency(connection, frequency, active=active, creating=False)
            validateDate(expectedDate, field="expectedDate")
            templateId = saveBudgetPlanTemplate(connection, templateId, templateDraft, plan["templateId"])
            if active or templateDraft is not None:
                validateCompleteExpenseTemplate(connection, templateId)
            connection.execute(
                "UPDATE sinkingFundPlans SET templateId = ?, frequency = ?, expectedDate = ?, active = ? WHERE ledgerId = currentLedgerId() AND id = ?",
                (templateId, frequency, expectedDate, 1 if active else 0, planId),
            )
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
            raise ValidationError("A template may have only one active Sinking Fund plan", field="templateId") from error
        raise


def deleteSinkingFundPlan(connection, planId):
    requireLedger(connection)
    with connection:
        cursor = connection.execute("DELETE FROM sinkingFundPlans WHERE ledgerId = currentLedgerId() AND (id = ?)", (planId,))
    if cursor.rowcount != 1:
        raise ValidationError("Sinking Fund plan does not exist")


def addCalendarMonths(calendarDate, monthCount):
    monthIndex = calendarDate.year * 12 + calendarDate.month - 1 + monthCount
    year, zeroBasedMonth = divmod(monthIndex, 12)
    month = zeroBasedMonth + 1
    return date(year, month, min(calendarDate.day, monthrange(year, month)[1]))


def sinkingFundOccurrenceRange(expectedDate, frequency, today):
    intervalMonths = {"monthly": 1, "quarterly": 3, "yearly": 12}[frequency]
    anchor = datetime.strptime(expectedDate, "%Y-%m-%d").date()
    monthDifference = (today.year - anchor.year) * 12 + today.month - anchor.month
    occurrenceIndex = monthDifference // intervalMonths
    occurrence = addCalendarMonths(anchor, occurrenceIndex * intervalMonths)
    while occurrence > today:
        occurrenceIndex -= 1
        occurrence = addCalendarMonths(anchor, occurrenceIndex * intervalMonths)
    nextOccurrence = addCalendarMonths(anchor, (occurrenceIndex + 1) * intervalMonths)
    if occurrence == today:
        return addCalendarMonths(anchor, (occurrenceIndex - 1) * intervalMonths), occurrence
    return occurrence, nextOccurrence


def calendarMonthDifference(earlierDate, laterDate):
    return (laterDate.year - earlierDate.year) * 12 + laterDate.month - earlierDate.month


def budgetTemplateSuggestions(connection, selectedDate=None):
    requireLedger(connection)
    selectedDate = selectedDate or date.today()
    if isinstance(selectedDate, str):
        validateDate(selectedDate)
        selectedDate = datetime.strptime(selectedDate, "%Y-%m-%d").date()
    windows = {
        "monthlyDays": applicationSettingInteger(connection, "monthlySuggestionWindowDays", 3),
        "quarterlyMonths": applicationSettingInteger(connection, "quarterlySuggestionWindowMonths", 1),
        "annualMonths": applicationSettingInteger(connection, "annualSuggestionWindowMonths", 3),
    }
    planRows = connection.execute(
        """SELECT templateId, frequency, expectedDate,
                  CASE frequency WHEN 'monthly' THEN 'Monthly' WHEN 'quarterly' THEN 'Quarterly' ELSE 'Yearly' END AS reason
           FROM scopedsinkingFundPlans WHERE active = 1
           UNION ALL
           SELECT templateId, 'monthly', expectedDate, 'Expected income' FROM scopedexpectedIncomePlans WHERE active = 1"""
    ).fetchall()
    linkedTemplateIds = set()
    suggestedTemplateIds = set()
    suggestionReasons = {}
    for row in planRows:
        linkedTemplateIds.add(row["templateId"])
        priorDate, upcomingDate = sinkingFundOccurrenceRange(
            row["expectedDate"], row["frequency"], selectedDate
        )
        if row["frequency"] == "monthly":
            nearestDays = min(abs((selectedDate - priorDate).days), abs((upcomingDate - selectedDate).days))
            matches = nearestDays <= windows["monthlyDays"]
        elif row["frequency"] == "quarterly":
            nearestMonths = min(
                abs(calendarMonthDifference(priorDate, selectedDate)),
                abs(calendarMonthDifference(selectedDate, upcomingDate)),
            )
            matches = nearestMonths <= windows["quarterlyMonths"]
        else:
            matches = any(
                0 <= calendarMonthDifference(selectedDate, occurrence) <= windows["annualMonths"]
                for occurrence in (priorDate, upcomingDate)
            )
        if matches:
            suggestedTemplateIds.add(row["templateId"])
            suggestionReasons[str(row["templateId"])] = row["reason"]
    return {
        **windows,
        "linkedTemplateIds": sorted(linkedTemplateIds),
        "suggestedTemplateIds": sorted(suggestedTemplateIds),
        "suggestionReasons": suggestionReasons,
    }


def sinkingFundSummary(connection, today=None):
    requireLedger(connection)
    today = today or date.today()
    setting = connection.execute("SELECT value FROM scopedapplicationSettings WHERE key = 'paychecksPerYear'").fetchone()
    paychecksPerYear = int(setting["value"]) if setting else None
    rows = connection.execute(
        """SELECT p.*, tt.name, tt.accountId, tt.description, tt.categoryId, tt.enteredAmountCents,
                  a.name AS accountName, a.accountClass,
                  a.active AS accountActive, c.name AS categoryName,
                  c.displayOrder AS categoryDisplayOrder, c.parentCategoryId,
                  parent.name AS parentCategoryName
           FROM sinkingFundPlans p
           JOIN scopedtransactionTemplates tt ON tt.id = p.templateId
           LEFT JOIN scopedaccounts a ON a.id = tt.accountId
           LEFT JOIN scopedcategories c ON c.id = tt.categoryId
           LEFT JOIN scopedcategories parent ON parent.id = c.parentCategoryId
           WHERE p.ledgerId = currentLedgerId() ORDER BY p.rowid"""
    ).fetchall()
    plans = []
    for row in rows:
        amountCents = row["enteredAmountCents"]
        sinkingFund = row["frequency"] != "monthly"
        contributionMonths = 3 if row["frequency"] == "quarterly" else 12
        monthlyContributionCents = None if not sinkingFund else (amountCents + contributionMonths - 1) // contributionMonths
        perPaycheckContributionCents = None
        if sinkingFund and paychecksPerYear:
            annualAmount = amountCents * (4 if row["frequency"] == "quarterly" else 1)
            perPaycheckContributionCents = (annualAmount + paychecksPerYear - 1) // paychecksPerYear
        priorDate, upcomingDate = sinkingFundOccurrenceRange(row["expectedDate"], row["frequency"], today)
        reserveTargetCents = None
        if sinkingFund:
            elapsedDays = (today - priorDate).days
            cycleDays = (upcomingDate - priorDate).days
            reserveTargetCents = (amountCents * elapsedDays + cycleDays - 1) // cycleDays
        plan = dict(row)
        plan.update({
            "monthlyContributionCents": monthlyContributionCents,
            "perPaycheckContributionCents": perPaycheckContributionCents,
            "reserveTargetCents": reserveTargetCents,
            "upcomingExpectedDate": upcomingDate.isoformat(),
        })
        plans.append(plan)
    activeSinkingFunds = [plan for plan in plans if plan["active"] and plan["frequency"] != "monthly"]
    activeMonthlyPlans = [plan for plan in plans if plan["active"] and plan["frequency"] == "monthly"]
    suggestionSetting = connection.execute(
        "SELECT value FROM scopedapplicationSettings WHERE key = 'suggestionRoundingCents'"
    ).fetchone()
    suggestionRoundingCents = int(suggestionSetting["value"]) if suggestionSetting else None
    currentMonthStart = today.replace(day=1)
    suggestionStart = addCalendarMonths(currentMonthStart, -3)
    suggestionRows = connection.execute(
        """SELECT c.id, c.name, c.displayOrder,
                  COALESCE(SUM(CASE WHEN t.transferId IS NULL THEN -t.amountCents ELSE 0 END), 0) AS threeMonthCents
           FROM scopedcategories c
           LEFT JOIN scopedtransactions t ON t.categoryId = c.id AND t.date >= ? AND t.date < ?
           WHERE c.active = 1 AND c.reportingRole = 'expense'
             AND NOT EXISTS(SELECT 1 FROM scopedcategories child WHERE child.parentCategoryId = c.id)
           GROUP BY c.id ORDER BY c.displayOrder, c.name, c.id""",
        (suggestionStart.isoformat(), currentMonthStart.isoformat()),
    ).fetchall()
    flexibleCategories = []
    for row in suggestionRows:
        suggestionCents = max(0, int((Decimal(row["threeMonthCents"]) / Decimal(3)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
        if suggestionRoundingCents and suggestionCents:
            suggestionCents = ((suggestionCents + suggestionRoundingCents - 1) // suggestionRoundingCents) * suggestionRoundingCents
        flexibleCategories.append({
            "id": row["id"], "name": row["name"], "displayOrder": row["displayOrder"],
            "suggestionCents": suggestionCents, "active": 1,
        })
    categorySuggestions = {row["id"]: row["suggestionCents"] for row in flexibleCategories}
    flexibleRows = connection.execute(
        """SELECT b.*, c.name AS categoryName, c.displayOrder
           FROM flexibleCategoryBudgets b JOIN scopedcategories c ON c.id = b.categoryId
           WHERE b.ledgerId = currentLedgerId() ORDER BY c.displayOrder, c.name, b.rowid"""
    ).fetchall()
    flexibleBudgets = []
    for row in flexibleRows:
        item = dict(row)
        item["suggestionCents"] = categorySuggestions.get(row["categoryId"], 0)
        flexibleBudgets.append(item)

    incomeRows = connection.execute(
        """SELECT p.*, tt.name, tt.accountId, tt.description, tt.categoryId, tt.enteredAmountCents,
                  a.name AS accountName, c.name AS categoryName
           FROM expectedIncomePlans p JOIN scopedtransactionTemplates tt ON tt.id = p.templateId
           LEFT JOIN scopedaccounts a ON a.id = tt.accountId LEFT JOIN scopedcategories c ON c.id = tt.categoryId
           WHERE p.ledgerId = currentLedgerId() ORDER BY p.rowid"""
    ).fetchall()
    expectedIncomePlans = []
    for row in incomeRows:
        item = dict(row)
        item["upcomingExpectedDate"] = sinkingFundOccurrenceRange(row["expectedDate"], "monthly", today)[1].isoformat()
        expectedIncomePlans.append(item)

    paymentRows = connection.execute(
        """SELECT p.*, a.name AS accountName FROM plannedCreditPayments p
           JOIN scopedaccounts a ON a.id = p.accountId WHERE p.ledgerId = currentLedgerId() ORDER BY p.rowid"""
    ).fetchall()
    plannedCreditPayments = []
    for row in paymentRows:
        item = dict(row)
        item["upcomingExpectedDate"] = sinkingFundOccurrenceRange(row["expectedDate"], "monthly", today)[1].isoformat()
        plannedCreditPayments.append(item)

    comingUpEnd = today + timedelta(days=7)
    comingUp = []
    for plan in plans:
        if plan["active"] and today <= datetime.strptime(plan["upcomingExpectedDate"], "%Y-%m-%d").date() <= comingUpEnd:
            comingUp.append({
                "date": plan["upcomingExpectedDate"], "item": plan["name"],
                "type": "Monthly Recurring" if plan["frequency"] == "monthly" else "Sinking Fund",
                "amountCents": plan["enteredAmountCents"], "id": f"budget-{plan['id']}",
            })
    for plan in expectedIncomePlans:
        if plan["active"] and today <= datetime.strptime(plan["upcomingExpectedDate"], "%Y-%m-%d").date() <= comingUpEnd:
            comingUp.append({
                "date": plan["upcomingExpectedDate"], "item": plan["name"], "type": "Expected Income",
                "amountCents": plan["enteredAmountCents"], "id": f"income-{plan['id']}",
            })
    for plan in plannedCreditPayments:
        if plan["active"] and today <= datetime.strptime(plan["upcomingExpectedDate"], "%Y-%m-%d").date() <= comingUpEnd:
            comingUp.append({
                "date": plan["upcomingExpectedDate"], "item": plan["description"], "type": "Debt Payment",
                "amountCents": plan["amountCents"], "id": f"payment-{plan['id']}",
            })
    comingUp.sort(key=lambda item: (item["date"], item["type"].lower(), item["item"].lower(), item["id"]))

    totalFlexibleCents = sum(item["monthlyTargetCents"] for item in flexibleBudgets if item["active"])
    totalExpectedIncomeCents = sum(item["enteredAmountCents"] for item in expectedIncomePlans if item["active"])
    totalCreditPaymentsCents = sum(item["amountCents"] for item in plannedCreditPayments if item["active"])
    totalMonthlyRecurringCents = sum(plan["enteredAmountCents"] for plan in activeMonthlyPlans)
    totalMonthlyContributionCents = sum(plan["monthlyContributionCents"] for plan in activeSinkingFunds)
    paymentAccountTotals = {}
    categoryTotals = {}
    for plan in activeMonthlyPlans:
        accountId = plan["accountId"]
        account = paymentAccountTotals.setdefault(accountId, {
            "accountId": accountId,
            "accountName": plan["accountName"] if accountId is not None else "Unassigned",
            "accountClass": plan["accountClass"],
            "amountCents": 0,
            "items": [],
        })
        categoryId = plan["categoryId"]
        category = categoryTotals.setdefault(categoryId, {
            "categoryId": categoryId,
            "categoryName": plan["categoryName"],
            "parentCategoryName": plan["parentCategoryName"],
            "displayOrder": plan["categoryDisplayOrder"],
            "amountCents": 0,
            "items": [],
        })
        for item in (account, category):
            item["amountCents"] += plan["enteredAmountCents"]
            item["items"].append({
                "id": plan["id"], "name": plan["name"],
                "upcomingExpectedDate": plan["upcomingExpectedDate"],
                "amountCents": plan["enteredAmountCents"],
            })
    monthlyRecurringByPaymentAccount = sorted(
        paymentAccountTotals.values(),
        key=lambda item: (
            item["accountId"] is None,
            0 if item["accountClass"] == "cash" else 1,
            item["accountName"].lower(),
            item["accountId"] or 0,
        ),
    )
    monthlyRecurringByCategory = sorted(
        categoryTotals.values(),
        key=lambda item: (
            item["displayOrder"] if item["displayOrder"] is not None else 0,
            item["categoryName"].lower(),
            item["categoryId"],
        ),
    )
    return {
        "paychecksPerYear": paychecksPerYear,
        "suggestionRoundingCents": suggestionRoundingCents,
        "plans": plans,
        "flexibleCategories": flexibleCategories,
        "flexibleBudgets": flexibleBudgets,
        "expectedIncomePlans": expectedIncomePlans,
        "plannedCreditPayments": plannedCreditPayments,
        "comingUp": comingUp,
        "totalReserveTargetCents": sum(plan["reserveTargetCents"] for plan in activeSinkingFunds),
        "totalMonthlyContributionCents": totalMonthlyContributionCents,
        "totalPerPaycheckContributionCents": None if not paychecksPerYear else sum(plan["perPaycheckContributionCents"] for plan in activeSinkingFunds),
        "totalMonthlyRecurringCents": totalMonthlyRecurringCents,
        "monthlyRecurringByPaymentAccount": monthlyRecurringByPaymentAccount,
        "monthlyRecurringByCategory": monthlyRecurringByCategory,
        "totalFlexibleCategoryBudgetCents": totalFlexibleCents,
        "totalPlannedCreditPaymentCents": totalCreditPaymentsCents,
        "totalExpectedIncomeCents": totalExpectedIncomeCents,
        "monthlyRequirementCents": totalMonthlyRecurringCents + totalFlexibleCents + totalCreditPaymentsCents + totalMonthlyContributionCents - totalExpectedIncomeCents,
    }


def savingsGoalBudgetItems(budget):
    monthlyPlans = (plan for plan in budget["plans"] if plan["frequency"] == "monthly")
    sinkingPlans = (plan for plan in budget["plans"] if plan["frequency"] != "monthly")
    groups = (
        ("Monthly Recurring", "Monthly", "plan", monthlyPlans, "name", "enteredAmountCents", 1),
        ("Flexible", "Flexible", "flexible", budget["flexibleBudgets"], "categoryName", "monthlyTargetCents", 1),
        ("Sinking Funds", "Sinking fund", "plan", sinkingPlans, "name", "monthlyContributionCents", 1),
        ("Payments & Income", "Debt payment", "payment", budget["plannedCreditPayments"], "description", "amountCents", 1),
        ("Payments & Income", "Expected income", "income", budget["expectedIncomePlans"], "name", "enteredAmountCents", -1),
    )
    return {
        f"{kind}:{item['id']}": {
            "key": f"{kind}:{item['id']}", "name": item[nameField], "group": group, "type": itemType,
            "monthlyCents": item[amountField] * sign, "active": bool(item["active"]),
            "accountId": item.get("accountId"),
        }
        for group, itemType, kind, items, nameField, amountField, sign in groups for item in items
    }


def savingsGoalTarget(fields, budget, budgetItems=None):
    if fields["fixedTargetCents"] is not None:
        return {"targetCents": fields["fixedTargetCents"]}
    selection = fields["selectedBudgetItems"]
    if selection is None:
        monthlyCents = budget["monthlyRequirementCents"]
        if fields["ignoreExpectedIncome"]:
            monthlyCents += budget["totalExpectedIncomeCents"]
    else:
        items = budgetItems if budgetItems is not None else savingsGoalBudgetItems(budget)
        selected = json.loads(selection)
        missing = [
            {"key": key, "name": items[key]["name"] if key in items else name}
            for key, name in selected.items() if key not in items or not items[key]["active"]
        ]
        if missing:
            return {"targetCents": None, "missingBudgetItems": missing}
        monthlyCents = sum(items[key]["monthlyCents"] for key in selected)
    unroundedCents = monthlyCents * fields["budgetMonths"]
    targetCents = unroundedCents
    if targetCents > 0 and fields["roundingCents"]:
        increment = fields["roundingCents"]
        targetCents = ((targetCents + increment - 1) // increment) * increment
    return {
        "monthlyBaseCents": monthlyCents,
        "unroundedTargetCents": unroundedCents,
        "targetCents": targetCents if targetCents > 0 else None,
    }


def savingsGoalSelection(requestValues, items, goal):
    stored = json.loads(goal["selectedBudgetItems"] or "{}") if goal is not None else {}
    scope = requestValues.get("budgetScope")
    if scope in (None, "all"):
        return None
    if scope != "selected":
        raise ValidationError("Choose a Budget scope.", field="budgetScope")
    keys = requestValues.get("selectedBudgetKeys")
    if not isinstance(keys, list) or not keys:
        raise ValidationError("Choose at least one Budget item.", field="selectedBudgetKeys")
    if any(not isinstance(key, str) or not re.fullmatch(
        rf"(?:removed:)?(?:plan|flexible|payment|income):{uuidPattern.pattern}", key
    ) for key in keys) or len(keys) != len(set(keys)):
        raise ValidationError("Choose each valid Budget item only once.", field="selectedBudgetKeys")
    selected = {}
    for key in keys:
        item = items.get(key)
        if item and (item["active"] or key in stored):
            selected[key] = item["name"]
        elif key in stored:
            selected[key] = stored[key]
        else:
            raise ValidationError("A selected Budget item is unavailable. Reopen the form to review the selection.",
                                  field="selectedBudgetKeys")
    return json.dumps(selected, sort_keys=True)


def savingsGoalTargetForRequest(connection, requestValues, fields, goal):
    if goal is not None and goal["selectedBudgetItems"] is not None and "budgetScope" not in requestValues:
        raise SubmissionConflict("Reload to edit this goal’s selected Budget items.")
    budget = sinkingFundSummary(connection) if fields["budgetMonths"] is not None else None
    fields["selectedBudgetItems"] = None
    items = None
    if budget is not None:
        if requestValues.get("budgetScope") == "selected":
            items = savingsGoalBudgetItems(budget)
        fields["selectedBudgetItems"] = savingsGoalSelection(requestValues, items or {}, goal)
        if fields["selectedBudgetItems"] is not None:
            fields["ignoreExpectedIncome"] = False
    return savingsGoalTarget(fields, budget, items)


def savingsGoalTargetConfigurationMatches(fields, goal):
    if goal is None:
        return False
    if any(fields[field] != goal[field] for field in fields if field != "selectedBudgetItems"):
        return False
    return (fields["selectedBudgetItems"] is None) == (goal["selectedBudgetItems"] is None) and (
        json.loads(fields["selectedBudgetItems"] or "{}").keys() == json.loads(goal["selectedBudgetItems"] or "{}").keys()
    )


def savingsGoalTargetFields(requestValues):
    basis = requestValues.get("targetBasis")
    if basis == "fixed":
        return {
            "fixedTargetCents": parseMoneyCents(requestValues.get("fixedTarget"), positiveOnly=True,
                                               field="fixedTarget", label="Target amount"),
            "budgetMonths": None, "ignoreExpectedIncome": False, "roundingCents": None,
        }
    if basis != "budget":
        raise ValidationError("Choose a target type.", field="targetBasis")
    message = "Months of budget must be a positive whole number."
    try:
        months = integerFieldValue(requestValues.get("budgetMonths"), message)
    except ValidationError as error:
        raise ValidationError(message, field="budgetMonths") from error
    if months < 1:
        raise ValidationError(message, field="budgetMonths")
    ignoreIncome = requestValues.get("ignoreExpectedIncome", False)
    if type(ignoreIncome) is not bool:
        raise ValidationError("Ignore expected income must be Boolean.", field="ignoreExpectedIncome")
    rounding = requestValues.get("rounding")
    return {
        "fixedTargetCents": None, "budgetMonths": months, "ignoreExpectedIncome": ignoreIncome,
        "roundingCents": None if rounding in (None, "") else parseMoneyCents(
            rounding, positiveOnly=True, field="rounding", label="Rounding increment"),
    }


def savingsGoalProgress(goal, target, today):
    savedCents = goal["savedCents"]
    remainingCents = None if target is None else max(0, target - savedCents)
    completed = remainingCents == 0
    paceCents = None
    contributions = None
    pastDue = False
    if goal["targetDate"] and remainingCents:
        deadline = date.fromisoformat(goal["targetDate"])
        pastDue = deadline < today
        if not pastDue:
            months = calendarMonthDifference(today, deadline)
            contributions = months + int(addCalendarMonths(today, months) <= deadline)
            paceCents = (remainingCents + contributions - 1) // contributions
    return {
        "remainingCents": remainingCents, "completed": completed,
        "aboveTargetCents": max(0, savedCents - target) if target is not None else None,
        "progressPercent": None if target is None else min(100, savedCents * 100 // target),
        "pastDue": pastDue, "contributions": contributions, "paceCents": paceCents,
    }


def savingsGoalsSummary(connection, budget=None, accounts=None, today=None, *, includeBudgetItems=False):
    today = today or date.today()
    rows = connection.execute("SELECT * FROM savingsGoals WHERE ledgerId = currentLedgerId() ORDER BY rowid").fetchall()
    if budget is None and (includeBudgetItems or any(row["budgetMonths"] is not None for row in rows)):
        budget = sinkingFundSummary(connection, today)
    budgetItems = savingsGoalBudgetItems(budget) if budget is not None and (
        includeBudgetItems or any(row["selectedBudgetItems"] is not None for row in rows)
    ) else None
    if accounts is None:
        accounts = accountBalances(connection, activeOnly=True, accountIds=list({row["accountId"] for row in rows}))
    byAccount = {}
    goals = []
    for account in accounts:
        if account["accountClass"] == "cash":
            byAccount[account["id"]] = {
                "accountId": account["id"], "accountName": account["name"], "balanceCents": account["balanceCents"],
                "count": 0, "savedCents": 0, "targetCents": 0,
            }
    for row in rows:
        account = byAccount[row["accountId"]]
        target = savingsGoalTarget(row, budget, budgetItems)
        goal = {
            **dict(row), **target, **savingsGoalProgress(row, target["targetCents"], today),
            "ignoreExpectedIncome": bool(row["ignoreExpectedIncome"]), "accountName": account["accountName"],
            "autoIncoming": bool(row["autoIncoming"]), "coverShortfalls": bool(row["coverShortfalls"]),
            "targetBasis": "fixed" if row["fixedTargetCents"] is not None else "budget",
            "savedValue": moneyInputValue(row["savedCents"]),
            "fixedTargetValue": moneyInputValue(row["fixedTargetCents"]) if row["fixedTargetCents"] is not None else "",
            "roundingValue": moneyInputValue(row["roundingCents"]) if row["roundingCents"] is not None else "",
        }
        selection = goal.pop("selectedBudgetItems")
        goal.pop("ledgerId")
        goal["budgetScope"] = "all" if selection is None else "selected"
        goal["selectedBudgetKeys"] = list(json.loads(selection)) if selection is not None else []
        account["count"] += 1
        account["savedCents"] += goal["savedCents"]
        if account["targetCents"] is None or goal["targetCents"] is None:
            account["targetCents"] = None
        else:
            account["targetCents"] += goal["targetCents"]
        goals.append(goal)
    accountTotals = []
    for account in byAccount.values():
        if account["count"]:
            account["unassignedCents"] = account["balanceCents"] - account["savedCents"]
            account["overAllocated"] = account["unassignedCents"] < 0
            account["shortfallCents"] = max(0, -account["unassignedCents"])
            accountTotals.append(account)
    goals.sort(key=lambda goal: goal["completed"])
    hasUnavailableTarget = any(goal["targetCents"] is None for goal in goals)
    return {
        **({"budgetItems": [item for item in budgetItems.values() if item["active"]]} if includeBudgetItems else {}),
        "goals": goals, "accounts": accountTotals, "count": len(goals),
        "targetCents": None if hasUnavailableTarget else sum(goal["targetCents"] for goal in goals),
        "savedCents": sum(goal["savedCents"] for goal in goals),
        "remainingCents": None if hasUnavailableTarget else sum(goal["remainingCents"] for goal in goals),
    }


def readSavingsGoal(connection, goalId):
    goalId = recordIdentifier(connection, "savingsGoals", goalId, "Savings goal is unavailable.")
    goal = connection.execute("SELECT * FROM scopedsavingsGoals WHERE id = ?", (goalId,)).fetchone()
    if goal is None:
        raise ValidationError("Savings goal is unavailable.")
    return goal


def checkSavingsGoalRevision(goal, revision):
    if integerFieldValue(revision, "Goal revision is required.") != goal["revision"]:
        raise SubmissionConflict("This goal changed. Close the dialog and reopen it.")


def savingsGoalAccount(connection, accountId):
    account = getAccount(connection, accountId, activeRequired=True)
    if account["accountClass"] != "cash":
        raise ValidationError("Choose an active cash account.", field="accountId")
    return accountBalances(connection, accountIds=[account["id"]])[0]


def savingsGoalUnassigned(connection, account):
    savedCents = sum(row[0] for row in connection.execute(
        "SELECT savedCents FROM scopedsavingsGoals WHERE accountId = ?", (account["id"],),
    ))
    return account["balanceCents"] - savedCents


def savingsGoalFillCents(targetCents, unassignedCents, savedInAccountCents, draftSavedCents):
    if targetCents is None or unassignedCents <= 0 or draftSavedCents < 0:
        return None
    maxSavedCents = min(targetCents, savedInAccountCents + unassignedCents, 9223372036854775807)
    if maxSavedCents > max(savedInAccountCents, draftSavedCents):
        return maxSavedCents
    return None


def savingsGoalSavedCents(rawSaved):
    return 0 if rawSaved in (None, "") else parseMoneyCents(rawSaved, field="saved", label="Saved amount")


def savingsGoalTargetPreview(connection, requestValues):
    fields = savingsGoalTargetFields(requestValues)
    with connection:
        connection.execute("BEGIN")
        goal = None
        if requestValues.get("goalId") is not None:
            goal = readSavingsGoal(connection, requestValues["goalId"])
            checkSavingsGoalRevision(goal, requestValues.get("revision"))
        result = savingsGoalTargetForRequest(connection, requestValues, fields, goal)
        if result["targetCents"] is None:
            result["canKeepUnavailableTarget"] = savingsGoalTargetConfigurationMatches(fields, goal)
        if requestValues.get("accountId") in (None, "") or result["targetCents"] is None:
            return result
        account = savingsGoalAccount(connection, requestValues["accountId"])
        savedInAccount = goal["savedCents"] if goal is not None and goal["accountId"] == account["id"] else 0
        try:
            draftSaved = savingsGoalSavedCents(requestValues.get("saved"))
        except ValidationError:
            # Keep the target preview available while the amount is being typed.
            return result
        suggestedSaved = savingsGoalFillCents(
            result["targetCents"], savingsGoalUnassigned(connection, account), savedInAccount, draftSaved,
        )
        if suggestedSaved is not None:
            result["unassignedHelper"] = {"amountCents": suggestedSaved, "inputValue": moneyInputValue(suggestedSaved)}
    return result


def validateSavingsGoalAllocation(savedCents, oldSavedCents, addedToAccountCents, targetCents, unassignedCents):
    if not 0 <= savedCents <= 9223372036854775807:
        raise ValidationError("Saved amount must be nonnegative and within the supported money range.", field="saved")
    # A changing live target or balance may leave a shortfall. Reductions can
    # repair it in stages, and an unrelated edit can preserve the earmark.
    if savedCents > oldSavedCents and (targetCents is None or savedCents > targetCents):
        raise ValidationError("Saved amount cannot exceed the current target.", field="saved")
    if addedToAccountCents > 0 and addedToAccountCents > unassignedCents:
        raise ValidationError("The account does not have enough unassigned money.", field="saved")


def goalPostingPlan(summary, movements, explicit=(), suppressed=()):
    """Calculate earmarks against the posted balance and the complete proposed cash change."""
    goals = {goal["id"]: goal for goal in summary["goals"]}
    changes = defaultdict(int)
    cashChanges = defaultdict(int)
    earmarkChanges = defaultdict(int)
    suppressed = set(suppressed)
    for accountId, cents in movements:
        cashChanges[accountId] += cents
    for goalId, cents in explicit:
        changes[goalId] += cents
        suppressed.add(goals[goalId]["accountId"])
    accounts = {account["accountId"]: account for account in summary["accounts"]}
    for goal in goals.values():
        accountId = goal["accountId"]
        if accountId in suppressed:
            continue
        unassigned = accounts[accountId]["unassignedCents"]
        cashChange = cashChanges[accountId]
        if cashChange > 0 and goal["autoIncoming"] and goal["targetCents"] is not None:
            changes[goal["id"]] = max(0, min(cashChange, unassigned + cashChange, goal["targetCents"] - goal["savedCents"]))
        elif cashChange < 0 and goal["coverShortfalls"]:
            # A prior shortfall does not consume earmarks from an unrelated posting.
            changes[goal["id"]] = -min(goal["savedCents"], max(0, -cashChange - max(0, unassigned)))
    invalid = {}
    increasedAccounts = set()
    for goalId, cents in changes.items():
        goal = goals[goalId]
        earmarkChanges[goal["accountId"]] += cents
        if cents > 0:
            increasedAccounts.add(goal["accountId"])
        try:
            validateSavingsGoalAllocation(goal["savedCents"] + cents, goal["savedCents"], 0, goal["targetCents"], 0)
        except ValidationError as error:
            invalid[goalId] = str(error)
    unassignedAfter = {accountId: account["unassignedCents"] + cashChanges[accountId] - earmarkChanges[accountId]
                       for accountId, account in accounts.items()}
    return {"changes": dict(changes), "invalid": invalid, "unassigned": unassignedAfter,
            "shortfalls": {accountId: -unassignedAfter[accountId] for accountId in increasedAccounts if unassignedAfter[accountId] < 0}}


def applyPostingGoals(connection, movements, choices=(), explicit=()):
    adjustments = list(explicit)
    suppressed = set()
    for accountId, cents, choice in choices:
        if choice is None:
            continue
        if choice == "unassigned":
            suppressed.add(accountId)
            continue
        if not isinstance(choice, dict) or set(choice) != {"goalId", "goalRevision"} or not cents:
            raise ValidationError("Choose a Savings Goal and enter a nonzero amount.", field="goalId")
        goal = readSavingsGoal(connection, choice["goalId"])
        checkSavingsGoalRevision(goal, choice["goalRevision"])
        if goal["accountId"] != accountId:
            raise ValidationError("Choose a Savings Goal on the selected account.", field="goalId")
        if cents < 0 and -cents > goal["savedCents"]:
            raise ValidationError("The goal does not have that much saved.", field="goalId")
        adjustments.append((goal["id"], cents))
    if not adjustments:
        # Older schemas can still be populated by historical import and recovery callers.
        if connection.execute("PRAGMA user_version").fetchone()[0] < 33:
            return
        if not connection.execute(
            "SELECT 1 FROM scopedsavingsGoals WHERE autoIncoming = 1 OR coverShortfalls = 1 LIMIT 1"
        ).fetchone():
            return
    summary = savingsGoalsSummary(connection)
    plan = goalPostingPlan(summary, movements, adjustments, suppressed)
    if plan["invalid"]:
        raise ValidationError(next(iter(plan["invalid"].values())), field="goalId")
    if plan["shortfalls"]:
        accountId, cents = min(plan["shortfalls"].items())
        account = next(account for account in summary["accounts"] if account["accountId"] == accountId)
        amount = formatLedgerMoney(cents, ledgerPreferences(connection))
        raise ValidationError(f"{account['accountName']} is short by {amount} for the selected Savings Goal adjustments.", field="goalId")
    for goalId, cents in plan["changes"].items():
        if cents:
            connection.execute("UPDATE savingsGoals SET savedCents = savedCents + ?, revision = revision + 1 WHERE ledgerId = currentLedgerId() AND id = ?", (cents, goalId))


def requireSavingsGoalEditor(connection):
    ledgerId = requireLedger(connection)
    if connection.actorKind == "integration":
        raise ValidationError("Savings goal edits require ledger editor access")
    if connection.actorKind == "user" and not connection.execute(
        "SELECT 1 FROM ledgerAccess WHERE ledgerId = ? AND userId = ? AND enabled = 1 AND role IN ('owner', 'member')",
        (ledgerId, connection.actorId),
    ).fetchone():
        raise ValidationError("Read-only Auditor access")
    return ledgerId


def saveSavingsGoal(connection, requestValues, goalId=None):
    name = requestValues.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100 or any(
        unicodedata.category(character) in {"Cc", "Cf", "Cs"} for character in name
    ):
        raise ValidationError("Name must contain 1 through 100 characters without control characters.", field="name")
    name = name.strip()
    nameKey = name.casefold()
    fields = savingsGoalTargetFields(requestValues)
    targetDate = requestValues.get("targetDate")
    if targetDate not in (None, ""):
        validateDate(targetDate, field="targetDate", label="Target date")
    savedCents = savingsGoalSavedCents(requestValues.get("saved"))
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        requireSavingsGoalEditor(connection)
        goal = readSavingsGoal(connection, goalId) if goalId is not None else None
        if goal is not None:
            checkSavingsGoalRevision(goal, requestValues.get("revision"))
        account = savingsGoalAccount(connection, requestValues.get("accountId"))
        existingNames = connection.execute(
            "SELECT name FROM scopedsavingsGoals WHERE accountId = ? AND id IS NOT ?",
            (account["id"], goalId),
        )
        if any(existing["name"].strip().casefold() == nameKey for existing in existingNames):
            raise ValidationError("A savings goal with this name already exists on this account.", field="name")
        automation = []
        for field, label in (("autoIncoming", "Auto-add incoming"), ("coverShortfalls", "Cover shortfalls")):
            enabled = requestValues.get(field, bool(goal[field]) if goal else False)
            if type(enabled) is not bool:
                raise ValidationError(f"{label} must be true or false.", field=field)
            if enabled and connection.execute(
                f"SELECT 1 FROM scopedsavingsGoals WHERE accountId = ? AND {field} = 1 AND id != ?",
                (account["id"], goalId or 0),
            ).fetchone():
                raise ValidationError(f"Another goal on this account already uses {label}.", field=field)
            automation.append(int(enabled))
        targetResult = savingsGoalTargetForRequest(connection, requestValues, fields, goal)
        target = targetResult["targetCents"]
        oldSaved = goal["savedCents"] if goal is not None else 0
        if target is None and not savingsGoalTargetConfigurationMatches(fields, goal):
            if targetResult.get("missingBudgetItems"):
                raise ValidationError("Review and replace or remove unavailable Budget items.", field="selectedBudgetKeys")
            raise ValidationError("The monthly budget must produce a positive target.", field="budgetMonths")
        if fields["fixedTargetCents"] is not None and savedCents > target:
            raise ValidationError("Saved amount cannot exceed the target amount.", field="saved")
        addedToAccount = savedCents - oldSaved if goal is not None and goal["accountId"] == account["id"] else savedCents
        validateSavingsGoalAllocation(savedCents, oldSaved, addedToAccount, target, savingsGoalUnassigned(connection, account))
        values = (account["id"], name, fields["fixedTargetCents"], fields["budgetMonths"],
                  int(fields["ignoreExpectedIncome"]), fields["roundingCents"], targetDate or None, savedCents,
                  fields["selectedBudgetItems"], *automation)
        if goal is None:
            goalId = connection.execute("""INSERT INTO savingsGoals
                (accountId, name, fixedTargetCents, budgetMonths, ignoreExpectedIncome, roundingCents, targetDate, savedCents, selectedBudgetItems, autoIncoming, coverShortfalls)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id""", values).fetchone()["id"]
        else:
            connection.execute("""UPDATE savingsGoals SET accountId = ?, name = ?, fixedTargetCents = ?, budgetMonths = ?,
                ignoreExpectedIncome = ?, roundingCents = ?, targetDate = ?, savedCents = ?,
                selectedBudgetItems = ?, autoIncoming = ?, coverShortfalls = ?, revision = revision + 1
                WHERE ledgerId = currentLedgerId() AND id = ?""", (*values, goalId))
    return goalId


def savingsGoalAllocation(connection, goalId, requestValues, *, save=False, simulatorRow=None):
    def prepare():
        goal = readSavingsGoal(connection, goalId)
        checkSavingsGoalRevision(goal, requestValues.get("revision"))
        account = savingsGoalAccount(connection, goal["accountId"])
        budget = sinkingFundSummary(connection) if goal["budgetMonths"] is not None else None
        target = savingsGoalTarget(goal, budget)["targetCents"]
        unassignedCents = savingsGoalUnassigned(connection, account)
        amounts = []
        for field, label in (("alreadyAllocated", "Already allocated"), ("allocate", "Allocate")):
            rawValue = requestValues.get(field)
            amounts.append(0 if rawValue in (None, "") else parseMoneyCents(rawValue, field=field, label=label))
        if amounts[0] < 0:
            raise ValidationError("Already allocated cannot be negative.", field="alreadyAllocated")
        alreadyAllocated, allocation = amounts
        savedCents = alreadyAllocated + allocation
        netIncrease = savedCents - goal["savedCents"]
        result = {"targetCents": target, "balanceCents": account["balanceCents"],
                  "unassignedCents": unassignedCents, "savedCents": savedCents}
        if not save:
            suggestedSaved = savingsGoalFillCents(target, unassignedCents, goal["savedCents"], savedCents)
            if suggestedSaved is not None and suggestedSaved > alreadyAllocated:
                suggestedAllocation = suggestedSaved - alreadyAllocated
                result["unassignedHelper"] = {
                    "amountCents": suggestedAllocation, "inputValue": moneyInputValue(suggestedAllocation),
                }
        try:
            validateSavingsGoalAllocation(savedCents, goal["savedCents"], netIncrease, target, unassignedCents)
        except ValidationError as error:
            if save:
                raise
            result.update(validationMessage=str(error), validationField="allocate")
        return result, netIncrease

    with connection:
        connection.execute("BEGIN IMMEDIATE" if save else "BEGIN")
        if save:
            requireSavingsGoalEditor(connection)
        if simulatorRow:
            planId, rowId = simulatorRow
            row = connection.execute("""SELECT goalId, executed FROM scopedsimulatorRows
                WHERE id = ? AND planId = ? AND rowType = 'goalAllocation'""", (rowId, planId)).fetchone()
            if not row or row["executed"] or row["goalId"] != goalId:
                raise SubmissionConflict("This Simulator row changed. Refresh the plan and try again.")
        result, netIncrease = prepare()
        if save and (not simulatorRow or netIncrease):
            connection.execute("""UPDATE savingsGoals SET savedCents = ?, revision = revision + 1
                WHERE ledgerId = currentLedgerId() AND id = ?""", (result["savedCents"], goalId))
            if simulatorRow:
                connection.execute("""UPDATE simulatorRows SET executed = 1, executedAllocationCents = ?
                    WHERE ledgerId = currentLedgerId() AND id = ? AND planId = ?""", (netIncrease, rowId, planId))
        if simulatorRow:
            result["executed"] = bool(netIncrease)
    return result


def deleteSavingsGoal(connection, goalId, revision):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        requireSavingsGoalEditor(connection)
        goal = readSavingsGoal(connection, goalId)
        checkSavingsGoalRevision(goal, revision)
        connection.execute("DELETE FROM savingsGoals WHERE ledgerId = currentLedgerId() AND id = ?", (goalId,))


def migrateToVersion19(connection):
    """Add authentication and durable proposals without rewriting financial records."""
    connection.executescript(securitySchemaSql)


def migrateToVersion20(connection):
    """Keep saved Owner corrections separate from immutable agent retry content."""
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(pendingSubmissions)")}
    if "reviewContent" not in columns:
        connection.execute("ALTER TABLE pendingSubmissions ADD COLUMN reviewContent TEXT")
    if "reviewVersion" not in columns:
        connection.execute("ALTER TABLE pendingSubmissions ADD COLUMN reviewVersion INTEGER NOT NULL DEFAULT 0 CHECK (reviewVersion >= 0)")


class SubmissionConflict(ValidationError):
    pass


def integrationLabel(label):
    if not isinstance(label, str):
        raise ValidationError("Label must be text")
    label = requireText(label, "Label")
    if len(label) > 128:
        raise ValidationError("Label must contain at most 128 characters")
    return label


def updateIntegrationLabel(connection, secretId, label):
    requireLedger(connection)
    label = integrationLabel(label)
    with connection:
        if not connection.execute("UPDATE integrationSecrets SET label = ? WHERE ledgerId = currentLedgerId() AND (id = ?)", (label, secretId)).rowcount:
            raise ValidationError("Integration secret does not exist")


def createIntegrationSecret(connection, label):
    requireLedger(connection)
    label = integrationLabel(label)
    with connection:
        return connection.execute(
            "INSERT INTO integrationSecrets (label, secret, creatorUserId) VALUES (?, ?, ?) RETURNING id",
            (label, secrets.token_urlsafe(32), connection.actorId if connection.actorKind == "user" else connection.execute("SELECT userId FROM ledgerAccess WHERE ledgerId = currentLedgerId() AND role = 'owner'").fetchone()[0]),
        ).fetchone()["id"]


def pendingKind(submitted):
    return submitted.get("type") if submitted.get("type") in ("transfer", "goal") else "transaction"


def pendingFields(kind):
    if kind == "goal":
        return ("goalId", "goalRevision", "amount")
    return ("date", "fromAccountId", "toAccountId", "description", "amount") if kind == "transfer" else ("date", "accountId", "description", "categoryId", "amount")


def validSubmissionRecordId(connection, table, value):
    if recordUsesUuids(connection, table):
        return isRecordUuid(value)
    return type(value) is int and 1 <= value <= 9223372036854775807


def submissionContent(connection, submitted, manual=False):
    if not isinstance(submitted, dict):
        raise ValidationError("Submission must be an object")
    kind = pendingKind(submitted)
    fields = {"submissionId", *pendingFields(kind)}
    if kind == "goal" and manual:
        raise ValidationError("Goal proposals are submitted by integrations.")
    if kind in {"transfer", "goal"}:
        fields.add("type")
    elif manual:
        fields.add("pinned")
    if manual and kind == "transaction" and submitted.get("categoryId") in (None, "", 0):
        raise ValidationError("Choose a category.", field="categoryId")
    if set(submitted) != fields:
        if kind == "goal":
            raise ValidationError("Submit only submissionId, type, goalId, goalRevision, and amount for a Savings Goal proposal.")
        raise ValidationError("Submit exactly the supported ordinary or transfer fields; transfers have type transfer and no Category")
    if not isinstance(submitted["submissionId"], str) or not 1 <= len(submitted["submissionId"]) <= 128 or not submitted["submissionId"].strip():
        raise ValidationError("Submission ID must contain 1 through 128 characters")
    if kind == "goal":
        if not validSubmissionRecordId(connection, "savingsGoals", submitted["goalId"]):
            raise ValidationError("Goal ID must be a UUID.", field="goalId")
        if type(submitted["goalRevision"]) is not int or not 1 <= submitted["goalRevision"] <= 9223372036854775807:
            raise ValidationError("Goal revision must be a positive integer.", field="goalRevision")
        pendingGoalAmount(submitted)
        return json.dumps(submitted, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    idFields = ("fromAccountId", "toAccountId") if kind == "transfer" else ("accountId", "categoryId")
    for field in idFields:
        value = submitted[field]
        table = "categories" if field == "categoryId" else "accounts"
        if not validSubmissionRecordId(connection, table, value):
            if not manual:
                label = "Category ID must be a UUID" if field == "categoryId" else "Account IDs must be UUIDs"
                raise ValidationError(label, field=field)
            label = {"fromAccountId": "From Account", "toAccountId": "To Account", "accountId": "Account", "categoryId": "Category"}[field]
            message = f"{label} is required." if value in (None, "") else f"{label} is unavailable."
            raise ValidationError(message, field=field)
    if any(not isinstance(submitted[field], str) for field in ("date", "description", "amount")):
        raise ValidationError("Date, Description, and Amount must be strings; Amount is entered USD, not ledger cents")
    if manual and kind == "transaction" and type(submitted["pinned"]) is not bool:
        raise ValidationError("Pin must be Boolean")
    return json.dumps(submitted, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def pendingGoalAmount(row):
    if not isinstance(row.get("amount"), str):
        raise ValidationError("Proposed amount must be entered as money text.", field="amount")
    cents = parseMoneyCents(row["amount"], field="amount")
    if not cents:
        raise ValidationError("Proposed amount must be nonzero.", field="amount")
    return cents


def reviewedGoal(connection, row):
    goal = readSavingsGoal(connection, row.get("goalId"))
    if type(row.get("goalRevision")) is not int or row["goalRevision"] != goal["revision"]:
        raise SubmissionConflict("Review the current Savings Goal and save the row before approval.", code="pendingGoalStale", field="goalId")
    return goal


def preparePending(connection, kind, row, pinned=False):
    requireLedger(connection)
    if kind == "goal":
        goal = reviewedGoal(connection, row)
        return (goal["id"], pendingGoalAmount(row)), None
    if kind == "transfer":
        return prepareTransfer(connection, row.get("date"), row.get("fromAccountId"), row.get("toAccountId"), row.get("amount"), row.get("description")), None
    values = prepareTransaction(connection, row.get("accountId"), row.get("date"), row.get("description"), row.get("categoryId"), row.get("amount"), pinned)
    return values, getSelectableCategory(connection, row.get("categoryId"))["reportingRole"]


def insertPending(connection, integrationId, submitted, originalContent, role, sourceSnapshot=None):
    requireLedger(connection)
    cursor = connection.execute(
        "INSERT INTO pendingSubmissions (integrationId, submissionId, originalContent, originalRole, kind, source, pinned, sourceSnapshot) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (integrationId, submitted["submissionId"], originalContent, role, pendingKind(submitted), "manual" if integrationId is None else "integration", int(submitted.get("pinned", False)), sourceSnapshot),
    )
    return dict(connection.execute("SELECT * FROM scopedpendingSubmissions WHERE id = ?", (cursor.fetchone()["id"],)).fetchone())


def integrationTransferReview(connection, submitted):
    requireLedger(connection)
    setting = connection.execute("SELECT value FROM scopedapplicationSettings WHERE key = 'integrationTransferDefaultDescription'").fetchone()
    if not setting or setting["value"] != "1":
        return submitted
    destination = getAccount(connection, submitted.get("toAccountId"), activeRequired=True)
    return {**submitted, "description": defaultTransferDescription(destination)}


def submitPendingEntry(connection, integrationId, submitted):
    requireLedger(connection)
    paired = integrationId is None and isinstance(submitted, dict) and "reimbursement" in submitted
    entry = {key: value for key, value in submitted.items() if key != "reimbursement"} if paired else submitted
    originalContent = submissionContent(connection, entry, manual=integrationId is None)
    kind = pendingKind(entry)
    if paired:
        reimbursement = submitted["reimbursement"]
        if kind != "transaction" or not isinstance(reimbursement, dict) or set(reimbursement) != {"accountId", "date", "description", "amount"}:
            raise ValidationError("Reimbursement requires an account, date, description, and amount for a transaction.")
        # Keep both drafts in the immutable request identity for retries.
        originalContent = json.dumps(submitted, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute("SELECT * FROM scopedpendingSubmissions WHERE integrationId IS ? AND submissionId = ?", (integrationId, submitted["submissionId"])).fetchone()
        if existing:
            if existing["originalContent"] != originalContent:
                if integrationId is None:
                    raise SubmissionConflict("Already submitted. Check Pending or Transactions.", code="pendingAlreadySubmitted")
                raise SubmissionConflict("Submission ID already used with different content")
            return dict(existing), False
        review = integrationTransferReview(connection, entry) if integrationId is not None and kind == "transfer" else entry
        values, role = preparePending(connection, kind, review, entry.get("pinned", False))
        if kind == "goal":
            goal = readSavingsGoal(connection, values[0])
            savingsGoalAccount(connection, goal["accountId"])
            budget = sinkingFundSummary(connection) if goal["budgetMonths"] is not None else None
            target = savingsGoalTarget(goal, budget)["targetCents"]
            validateSavingsGoalAllocation(goal["savedCents"] + values[1], goal["savedCents"], 0, target, 0)
        if paired:
            reimbursementValues = prepareReimbursement(
                connection, values[4], reimbursement["accountId"], reimbursement["date"], reimbursement["description"], reimbursement["amount"],
            )
            companion = {**reimbursement, "submissionId": str(uuid4()), "categoryId": reimbursementValues[4], "pinned": False}
            companionContent = submissionContent(connection, companion, manual=True)
        proposal = insertPending(connection, integrationId, entry, originalContent, role)
        if paired:
            insertPending(connection, None, companion, companionContent, "income")
        if review != entry:
            # Keep original request content for retry identity; only review content is normalized.
            connection.execute("UPDATE pendingSubmissions SET reviewContent = ? WHERE ledgerId = currentLedgerId() AND (id = ?)", (json.dumps(review, ensure_ascii=False, sort_keys=True), proposal["id"]))
            proposal = dict(connection.execute("SELECT * FROM scopedpendingSubmissions WHERE id = ?", (proposal["id"],)).fetchone())
        return proposal, True


def pendingCounts(rows):
    transactions = sum(row["kind"] == "transaction" for row in rows)
    transfers = sum(row["kind"] == "transfer" for row in rows)
    goals = len(rows) - transactions - transfers
    return {"count": len(rows), "transactionCount": transactions, "transferCount": transfers,
            **({"goalCount": goals} if goals else {})}


def pendingReviewSummary(rows):
    if not isinstance(rows, list):
        raise ValidationError("Summary rows must be a list")
    totals = {"transaction": 0, "transfer": 0}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"kind", "amount"} or row["kind"] not in ("transaction", "transfer"):
            raise ValidationError("Each summary row requires a proposal kind and entered Amount")
        kind = row["kind"]
        try:
            if not isinstance(row["amount"], str):
                raise ValidationError("Amount must be entered USD text")
            amountCents = parseMoneyCents(row["amount"], positiveOnly=kind == "transfer")
        except ValidationError:
            # An invalid amount makes its entire kind unavailable; never show a partial sum.
            totals[kind] = None
        else:
            if totals[kind] is not None:
                # Entered signs are already user-facing: refunds/reversals subtract.
                # Each transfer proposal contributes once, without creating ledger rows.
                totals[kind] += amountCents
    return {"transactionCents": totals["transaction"], "transferCents": totals["transfer"]}


def pendingReviewRows(connection):
    requireLedger(connection)
    reviewRows = []
    for proposal in connection.execute(
        "SELECT p.*, s.label FROM pendingSubmissions p LEFT JOIN scopedintegrationSecrets s ON s.id = p.integrationId WHERE p.ledgerId = currentLedgerId() AND p.status = 'Pending' ORDER BY p.rowid"
    ):
        submitted = json.loads(proposal["reviewContent"] or proposal["originalContent"])
        submitted.pop("reimbursement", None)
        review = {**submitted, "id": proposal["id"], "kind": proposal["kind"], "source": proposal["source"], "pinned": bool(proposal["pinned"]), "submissionId": proposal["submissionId"], "label": "Manual" if proposal["source"] == "manual" else proposal["label"], "originalRole": proposal["originalRole"], "reviewVersion": proposal["reviewVersion"]}
        category = connection.execute("SELECT reportingRole FROM scopedcategories WHERE id = ?", (submitted.get("categoryId"),)).fetchone()
        review["currentRole"] = category["reportingRole"] if category else None
        review["roleChanged"] = proposal["kind"] == "transaction" and review["currentRole"] != review["originalRole"]
        try:
            values, role = preparePending(connection, proposal["kind"], submitted)
            review["ledgerAmountCents"] = values[3] if proposal["kind"] == "transaction" else None
            review["validationError"] = None
        except ValidationError as error:
            review["ledgerAmountCents"] = None
            review["validationError"] = str(error)
        if review["kind"] == "goal":
            review["goalStale"] = review["validationError"] is not None
        reviewRows.append(review)
    return reviewRows


def pendingGoalProjection(connection, rows):
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not validSubmissionRecordId(connection, "pendingSubmissions", row.get("id")) for row in rows):
        raise ValidationError("Submit the reviewed Pending rows.")
    with connection:
        connection.execute("BEGIN")
        summary = savingsGoalsSummary(connection)
        goals = {goal["id"]: goal for goal in summary["goals"]}
        adjustments, movements, invalid, unavailable = [], [], {}, set()
        for row in rows:
            kind = row.get("kind")
            if kind == "goal":
                goalId = row.get("goalId")
                goal = goals.get(goalId) if isRecordUuid(goalId) or type(goalId) is int else None
                try:
                    if not goal:
                        raise ValidationError("Savings goal is unavailable.")
                    cents = pendingGoalAmount(row)
                    if row.get("selected") is True:
                        adjustments.append((goalId, cents))
                    else:
                        validateSavingsGoalAllocation(goal["savedCents"] + cents, goal["savedCents"], 0, goal["targetCents"], 0)
                except ValidationError as error:
                    invalid[row["id"]] = str(error)
                    if goal and row.get("selected") is True:
                        unavailable.add(goal["accountId"])
            elif row.get("selected") is True and kind in {"transaction", "transfer"}:
                try:
                    values, _ = preparePending(connection, kind, row)
                    movements.extend(transferMovements(values) if kind == "transfer" else [transactionMovement(values)])
                except ValidationError:
                    fields = ("fromAccountId", "toAccountId") if kind == "transfer" else ("accountId",)
                    unavailable.update(row[field] for field in fields if isRecordUuid(row.get(field)) or type(row.get(field)) is int)
        plan = goalPostingPlan(summary, movements, adjustments)
        for row in rows:
            if row.get("kind") == "goal" and row.get("selected") is True and (isRecordUuid(row.get("goalId")) or type(row.get("goalId")) is int) and row["goalId"] in plan["invalid"]:
                invalid[row["id"]] = plan["invalid"][row["goalId"]]
        return {"savingsGoals": summary, "invalid": invalid,
                "unassigned": {key: None if key in unavailable else value for key, value in plan["unassigned"].items()}}


def validatePendingReviewVersion(proposal, reviewVersion):
    if type(reviewVersion) is not int or reviewVersion != proposal["reviewVersion"]:
        raise SubmissionConflict("This item changed. Refresh Pending.", code="pendingStale", rowId=proposal["id"])


def validatedReview(connection, proposal, row):
    requireLedger(connection)
    fields = pendingFields(proposal["kind"])
    if set(row) - {*fields, "id", "reviewedRole", "reviewVersion", "kind"} or row.get("kind", proposal["kind"]) != proposal["kind"]:
        raise ValidationError("Proposal kind is fixed; submit only its review fields")
    content = {key: row.get(key) for key in fields}
    submitted = {"submissionId": proposal["submissionId"], **content}
    if proposal["kind"] in {"transfer", "goal"}:
        submitted["type"] = proposal["kind"]
    submissionContent(connection, submitted)
    values, role = preparePending(connection, proposal["kind"], content, bool(proposal["pinned"]))
    if proposal["kind"] == "transaction" and row.get("reviewedRole") != role:
        raise SubmissionConflict("Category Reporting Role changed. Check the amount sign.", field="categoryId", code="pendingRoleChanged")
    return content, values


def savePendingReview(connection, proposalId, row, integrationUpdate=False):
    requireLedger(connection)
    if not isinstance(row, dict):
        raise ValidationError("Review fields must be an object")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        proposal = connection.execute("SELECT * FROM scopedpendingSubmissions WHERE id = ?", (proposalId,)).fetchone()
        if integrationUpdate and (not proposal or proposal["kind"] == "goal"):
            return None
        if not proposal or proposal["status"] != "Pending":
            raise SubmissionConflict("This item is no longer Pending. Refresh the list.", code="pendingStale", rowId=proposalId)
        requiredFields = {*pendingFields(proposal["kind"]), "reviewVersion"}
        if proposal["kind"] != "goal" and (not integrationUpdate or proposal["kind"] == "transaction"):
            requiredFields.add("reviewedRole")
        if set(row) != requiredFields:
            raise ValidationError("Submit only the fields for this proposal kind and review metadata")
        validatePendingReviewVersion(proposal, row["reviewVersion"])
        if integrationUpdate and proposal["kind"] == "transfer":
            # Validate the request shape/types before replacing only its description.
            submissionContent(connection, {"submissionId": proposal["submissionId"], "type": "transfer", **{key: row[key] for key in pendingFields("transfer")}})
            row = integrationTransferReview(connection, row)
        content, values = validatedReview(connection, proposal, row)
        nextVersion = proposal["reviewVersion"] + 1
        connection.execute("UPDATE pendingSubmissions SET reviewContent = ?, reviewVersion = ? WHERE ledgerId = currentLedgerId() AND (id = ?)", (json.dumps(content, ensure_ascii=False, sort_keys=True), nextVersion, proposalId))
    return nextVersion


def decidePendingTransactions(connection, decision, rows, approveAll=False):
    requireLedger(connection)
    if type(approveAll) is not bool or (approveAll and decision != "approve"):
        raise ValidationError("Approve All is only available for approval")
    if decision not in {"approve", "reject"} or not isinstance(rows, list) or not rows:
        raise ValidationError("Select proposals and choose Approve or Reject")
    if any(not isinstance(row, dict) or not validSubmissionRecordId(connection, "pendingSubmissions", row.get("id")) for row in rows):
        raise ValidationError("Each selected proposal requires a UUID")
    proposalIds = [row["id"] for row in rows]
    if len(set(proposalIds)) != len(proposalIds):
        raise ValidationError("A proposal may only be selected once")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        if approveAll:
            pendingIds = {proposal["id"] for proposal in connection.execute("SELECT id FROM scopedpendingSubmissions WHERE status = 'Pending'")}
            if pendingIds != set(proposalIds):
                raise SubmissionConflict("The Pending list changed. Refresh it.", code="pendingStale")
        decisions = []
        movements = []
        adjustments = []
        for row in rows:
            proposal = connection.execute("SELECT * FROM scopedpendingSubmissions WHERE id = ?", (row["id"],)).fetchone()
            if not proposal or proposal["status"] != "Pending":
                raise SubmissionConflict("A selected item is no longer Pending. Refresh the list.", code="pendingStale", rowId=row["id"])
            validatePendingReviewVersion(proposal, row.get("reviewVersion", 0))
            if approveAll:
                savedContent = json.loads(proposal["reviewContent"] or proposal["originalContent"])
                if any(row.get(field) != savedContent[field] for field in pendingFields(proposal["kind"])):
                    raise SubmissionConflict("Save or cancel this row’s edits before approving all.", rowId=row["id"])
            kind = proposal["kind"]
            values = None
            if decision == "approve":
                try:
                    if kind == "goal":
                        reviewedGoal(connection, json.loads(proposal["reviewContent"] or proposal["originalContent"]))
                    _, values = validatedReview(connection, proposal, row)
                except ValidationError as error:
                    error.rowId = row["id"]
                    raise
                if kind == "transfer":
                    movements.extend(transferMovements(values))
                elif kind == "transaction":
                    movements.append(transactionMovement(values))
                else:
                    adjustments.append(values)
            decisions.append((row["id"], kind, values))
        if decision == "approve":
            applyPostingGoals(connection, movements, explicit=adjustments)
        for proposalId, kind, values in decisions:
            transactionId = transferId = None
            if values is not None and kind == "transfer":
                transferId, _ = insertTransfer(connection, values)
            elif values is not None and kind == "transaction":
                transactionId = insertTransaction(connection, values)
            connection.execute("UPDATE pendingSubmissions SET status = ?, transactionId = ?, transferId = ? WHERE ledgerId = currentLedgerId() AND (id = ?)", ("Approved" if decision == "approve" else "Rejected", transactionId, transferId, proposalId))
    return len(rows)


def ledgerMoveSnapshot(connection, transactionId=None, transferId=None):
    requireLedger(connection)
    if (transactionId is None) == (transferId is None):
        raise ValidationError("Choose one ledger event")
    if transferId is not None:
        rows = connection.execute("SELECT * FROM scopedtransactions WHERE transferId = ? ORDER BY amountCents, id", (transferId,)).fetchall()
        if not validTransferRows(rows):
            raise ValidationError("Transfer is incomplete or invalid")
    else:
        row = connection.execute("SELECT * FROM scopedtransactions WHERE id = ?", (transactionId,)).fetchone()
        if not row or row["transferId"] is not None:
            raise ValidationError("This entry is unavailable. Refresh Transactions.")
        if row["categoryId"] is None:
            raise ValidationError("Choose a category before moving to Pending.")
        rows = [row]
    snapshot = [{key: row[key] for key in ("id", "eventIdentity", "accountId", "date", "description", "amountCents", "categoryId", "transferId", "pinned")} for row in rows]
    if transferId is None:
        snapshot[0]["reportingRole"] = connection.execute("SELECT reportingRole FROM scopedcategories WHERE id = ?", (rows[0]["categoryId"],)).fetchone()["reportingRole"]
    snapshot[0]["enteredAmount"] = moneyInputValue(-rows[0]["amountCents"] if transferId is not None else storedAmountForCategory(snapshot[0]["reportingRole"], rows[0]["amountCents"]))
    return snapshot


def moveLedgerToPending(connection, requestId, snapshot, transactionId=None, transferId=None):
    requireLedger(connection)
    if not isinstance(requestId, str) or not 1 <= len(requestId) <= 128 or not requestId.strip() or not isinstance(snapshot, list):
        raise ValidationError("Move requires a request identity and reviewed snapshot")
    originalSnapshot = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute("SELECT * FROM scopedpendingSubmissions WHERE source = 'manual' AND submissionId = ?", (requestId,)).fetchone()
        if existing:
            if json.loads(existing["sourceSnapshot"] or "null") != snapshot:
                raise SubmissionConflict("Move identity already used with another event")
            # Retry before source lookup: a reused ledger ID is never removed.
            return dict(existing), False
        current = ledgerMoveSnapshot(connection, transactionId, transferId)
        if current != snapshot:
            raise SubmissionConflict("This entry changed. Reopen it before moving to Pending.")
        first = current[0]
        submitted = {"submissionId": requestId, "date": first["date"], "description": first["description"]}
        if transferId is not None:
            submitted.update(type="transfer", fromAccountId=first["accountId"], toAccountId=current[1]["accountId"], amount=moneyInputValue(current[1]["amountCents"]))
            role = None
        else:
            role = first["reportingRole"]
            enteredCents = storedAmountForCategory(role, first["amountCents"])
            submitted.update(accountId=first["accountId"], categoryId=first["categoryId"], amount=moneyInputValue(enteredCents), pinned=bool(first["pinned"]))
        proposal = insertPending(connection, None, submitted, submissionContent(connection, submitted, manual=True), role, originalSnapshot)
        applyPostingGoals(connection, [(row["accountId"], -row["amountCents"]) for row in current])
        for sourceRow in current:
            connection.execute("UPDATE simulatorRows SET executed = 0, executedTransactionId = NULL WHERE ledgerId = currentLedgerId() AND (executedTransactionId = ?)", (sourceRow["id"],))
            connection.execute("DELETE FROM transactions WHERE ledgerId = currentLedgerId() AND (id = ?)", (sourceRow["id"],))
        return proposal, True


def moneyInputValue(cents):
    return ("-" if cents < 0 else "") + f"{abs(cents) // 100}.{abs(cents) % 100:02d}"


def migrateToVersion21(connection):
    """Preserve proposals and history while adding kinds, Manual identity and selector pins."""
    proposalColumns = {row["name"] for row in connection.execute("PRAGMA table_info(pendingSubmissions)")}
    if "kind" not in proposalColumns:
        connection.executescript("""
        BEGIN IMMEDIATE;
        DROP INDEX IF EXISTS pendingStatusIndex;
        ALTER TABLE pendingSubmissions RENAME TO previousPendingSubmissions;
        CREATE TABLE pendingSubmissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            integrationId INTEGER REFERENCES integrationSecrets(id) ON DELETE RESTRICT,
            submissionId TEXT NOT NULL,
            originalContent TEXT NOT NULL,
            reviewContent TEXT,
            reviewVersion INTEGER NOT NULL DEFAULT 0 CHECK (reviewVersion >= 0),
            originalRole TEXT CHECK (originalRole IN ('income', 'expense')),
            kind TEXT NOT NULL DEFAULT 'transaction' CHECK (kind IN ('transaction', 'transfer')),
            source TEXT NOT NULL DEFAULT 'integration' CHECK (source IN ('integration', 'manual')),
            pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1)),
            sourceSnapshot TEXT,
            status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending', 'Approved', 'Rejected')),
            transactionId INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
            transferId TEXT,
            CHECK ((source = 'manual' AND integrationId IS NULL) OR (source = 'integration' AND integrationId IS NOT NULL)),
            CHECK ((kind = 'transaction' AND originalRole IS NOT NULL AND transferId IS NULL) OR (kind = 'transfer' AND originalRole IS NULL AND transactionId IS NULL)),
            UNIQUE(integrationId, submissionId)
        );
        INSERT INTO pendingSubmissions (id, integrationId, submissionId, originalContent, reviewContent, reviewVersion, originalRole, status, transactionId)
            SELECT id, integrationId, submissionId, originalContent, reviewContent, reviewVersion, originalRole, status, transactionId FROM previousPendingSubmissions;
        DROP TABLE previousPendingSubmissions;
        CREATE UNIQUE INDEX manualSubmissionIdentity ON pendingSubmissions(submissionId) WHERE source = 'manual';
        CREATE INDEX pendingStatusIndex ON pendingSubmissions(status, id);
        COMMIT;
    """)
    accountColumns = {row["name"] for row in connection.execute("PRAGMA table_info(accounts)")}
    if "pinnedForSelection" not in accountColumns:
        connection.execute("""ALTER TABLE accounts ADD COLUMN pinnedForSelection INTEGER NOT NULL DEFAULT 0 CHECK (pinnedForSelection IN (0, 1) AND (pinnedForSelection = 0 OR (active = 1 AND accountClass IN ('cash', 'credit'))));""")
    transactionColumns = {row["name"] for row in connection.execute("PRAGMA table_info(transactions)")}
    if "eventIdentity" not in transactionColumns:
        # Moving removes a ledger event. Later approval must create new row IDs,
        # while an event token also identifies stale snapshots independently of IDs.
        transactionSql = schemaSql[schemaSql.index("CREATE TABLE IF NOT EXISTS transactions ("):schemaSql.index("CREATE TABLE IF NOT EXISTS transactionTemplates (")]
        transactionSql = transactionSql.replace("IF NOT EXISTS transactions", "transactionsNext").replace("id INTEGER PRIMARY KEY,", "id INTEGER PRIMARY KEY AUTOINCREMENT,", 1).replace("    transferId TEXT,", "    eventIdentity TEXT,\n    transferId TEXT,")
        connection.commit()
        connection.execute("PRAGMA foreign_keys = OFF")
        try:
            connection.executescript("BEGIN IMMEDIATE;\n" + transactionSql + """
                INSERT INTO transactionsNext (id, accountId, date, description, amountCents, categoryId, transferId, pinned, eventIdentity)
                    SELECT id, accountId, date, description, amountCents, categoryId, transferId, pinned, lower(hex(randomblob(16))) FROM transactions;
                DROP TABLE transactions;
                ALTER TABLE transactionsNext RENAME TO transactions;
                CREATE TRIGGER ledgerEventIdentity AFTER INSERT ON transactions WHEN NEW.eventIdentity IS NULL
                    BEGIN UPDATE transactions SET eventIdentity = lower(hex(randomblob(16))) WHERE id = NEW.id; END;
            """ + schemaSql + "COMMIT;")
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.execute("PRAGMA foreign_keys = ON")


# A scoped connection is request-local. No process-global active ledger exists.
ledgerTables = (
    "accounts", "categories", "applicationSettings", "transactions",
    "transactionTemplates", "sinkingFundPlans", "flexibleCategoryBudgets",
    "expectedIncomePlans", "plannedCreditPayments", "simulatorPlans",
    "simulatorRows", "integrationSecrets", "pendingSubmissions",
)


browserRecordTables = frozenset({
    "accounts", "categories", "transactions", "transactionTemplates", "sinkingFundPlans",
    "flexibleCategoryBudgets", "expectedIncomePlans", "plannedCreditPayments", "simulatorPlans",
    "simulatorRows", "savingsGoals", "pendingSubmissions",
})


randomUuidSql = """lower(hex(randomblob(4)) || '-' || hex(randomblob(2)) || '-4' ||
        substr(hex(randomblob(2)), 2) || '-' || substr('89ab', (random() & 3) + 1, 1) ||
        substr(hex(randomblob(2)), 2) || '-' || hex(randomblob(6)))"""


def installBrowserRecordIds(connection):
    # The browser UUID is independent of the row ID, which some legacy tables can reuse.
    connection.execute("""CREATE TABLE IF NOT EXISTS browserRecordIds (
        publicId TEXT PRIMARY KEY NOT NULL, ledgerId TEXT NOT NULL REFERENCES ledgers(id) ON DELETE CASCADE,
        recordType TEXT NOT NULL, recordId INTEGER NOT NULL, active INTEGER NOT NULL CHECK(active IN (0, 1))
    )""")
    connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS activeBrowserRecordId
        ON browserRecordIds(ledgerId, recordType, recordId) WHERE active = 1""")
    connection.execute("""CREATE INDEX IF NOT EXISTS browserRecordLookup
        ON browserRecordIds(ledgerId, recordType, recordId, active)""")
    tables = browserRecordTables - {table for table in uuidKeyTables if recordUsesUuids(connection, table)}
    for table in sorted(tables):
        connection.execute(f"""INSERT INTO browserRecordIds (publicId, ledgerId, recordType, recordId, active)
            SELECT {randomUuidSql}, row.ledgerId, '{table}', row.id, 1 FROM {table} AS row
            WHERE NOT EXISTS (SELECT 1 FROM browserRecordIds b
                WHERE b.ledgerId = row.ledgerId AND b.recordType = '{table}' AND b.recordId = row.id AND b.active = 1)""")
        connection.execute(f"""CREATE TRIGGER IF NOT EXISTS browserIdInsert_{table} AFTER INSERT ON {table}
            BEGIN INSERT INTO browserRecordIds (publicId, ledgerId, recordType, recordId, active)
                VALUES ({randomUuidSql}, NEW.ledgerId, '{table}', NEW.id, 1); END""")
        connection.execute(f"""CREATE TRIGGER IF NOT EXISTS browserIdDelete_{table} AFTER DELETE ON {table}
            BEGIN UPDATE browserRecordIds SET active = 0 WHERE ledgerId = OLD.ledgerId
                AND recordType = '{table}' AND recordId = OLD.id AND active = 1; END""")


def createDailyBackupState(connection):
    key = singletonKeys["dailyBackupState"]
    connection.execute(f"""CREATE TABLE IF NOT EXISTS dailyBackupState (
        id TEXT PRIMARY KEY NOT NULL DEFAULT ('{key}') CHECK(id = '{key}'),
        backupDate TEXT NOT NULL,
        failed INTEGER NOT NULL CHECK(failed IN (0, 1)))""")


def dailyBackupFailure(connection):
    return bool(connection.execute("SELECT 1 FROM dailyBackupState WHERE failed = 1").fetchone())


def backupDatabaseBeforeWrite(databasePath, destinationPath):
    # The live writer holds BEGIN IMMEDIATE. A separate reader copies only
    # committed pages, and the reserved writer lock excludes other writers.
    def checkProgress(status, remaining, total):
        if status in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise sqlite3.OperationalError("Database busy during daily backup")

    with closing(sqlite3.connect(databasePath.as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(destinationPath)) as destination:
            source.backup(destination, pages=128, progress=checkProgress)
            clearBrowserSessionsFromBackup(destination)
            verifyDailyBackup(destination)


def verifyDailyBackup(connection, *, existingCopy=False):
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version != schemaVersion and not (existingCopy and 32 <= version < schemaVersion):
        raise sqlite3.DatabaseError("Daily backup has an unexpected schema version")
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise sqlite3.DatabaseError("Daily backup failed the integrity check")
    if connection.execute("PRAGMA foreign_key_check").fetchone():
        raise sqlite3.DatabaseError("Daily backup failed the foreign key check")
    if connection.execute("SELECT 1 FROM browserSessions LIMIT 1").fetchone():
        raise sqlite3.DatabaseError("Daily backup contains saved browser sessions")


def pruneDailyBackups(backupPath):
    prefix = backupPath.name[:-len("YYYY-MM-DD.db")]
    datedBackups = re.compile(re.escape(prefix) + r"([0-9]{4}-[0-9]{2}-[0-9]{2})\.db")
    candidates = []
    for path in backupPath.parent.iterdir():
        match = datedBackups.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        try:
            date.fromisoformat(match[1])
        except ValueError:
            continue
        candidates.append(path)
    for expired in sorted(candidates)[:-30]:
        expired.unlink()


class LedgerConnection(sqlite3.Connection):
    ledgerId = None
    actorKind = "system"
    actorId = "cli"
    actorLabel = "Command line"
    auditOperation = None
    dailyBackupDatabase = None
    dailyBackupWriteStarted = False
    def execute(self, statement, parameters=(), /):
        return self.executeWithDailyBackup(super().execute, statement, parameters)

    def executemany(self, statement, parameters, /):
        return self.executeWithDailyBackup(super().executemany, statement, parameters)

    def executeWithDailyBackup(self, execute, statement, parameters):
        if self.dailyBackupDatabase is None or self.dailyBackupWriteStarted:
            return execute(statement, parameters)

        # Runtime mutations enter through execute/executemany. Schema setup,
        # migrations and offline copies use connections with the hook disabled.
        # An explicit runtime write transaction already holds BEGIN IMMEDIATE.
        words = statement.split(None, 1)
        verb = words[0].upper() if words else ""
        if verb not in {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER"}:
            return execute(statement, parameters)
        if not self.in_transaction:
            super().execute("BEGIN IMMEDIATE")
        day = date.today().isoformat()
        previous = super().execute("SELECT backupDate FROM dailyBackupState").fetchone()
        schemaWrite = verb in {"CREATE", "DROP", "ALTER"}
        if previous and previous[0] >= day:
            changesBefore = self.total_changes
            result = execute(statement, parameters)
            self.dailyBackupWriteStarted = schemaWrite or (verb == "INSERT" and result.description is not None) or self.total_changes != changesBefore
            return result

        databasePath = self.dailyBackupDatabase
        name = "finance" if databasePath.name == "finance.db" else f"db-{databasePath.name}"
        backupPath = databasePath.parent / "backups" / f"{name}-daily-{day}.db"
        stagedPath, failure = self.stageDailyBackup(databasePath, backupPath)
        try:
            changesBefore = self.total_changes
            result = execute(statement, parameters)
            if self.total_changes == changesBefore and not schemaWrite and not (verb == "INSERT" and result.description is not None):
                return result
            if not failure and stagedPath:
                try:
                    stagedPath.replace(backupPath)
                except OSError as error:
                    failure = error
            super().execute("""INSERT INTO dailyBackupState (backupDate, failed) VALUES (?, ?)
                ON CONFLICT(id) DO UPDATE SET backupDate = excluded.backupDate, failed = excluded.failed""",
                (day, int(failure is not None)))
            self.dailyBackupWriteStarted = True
            if failure:
                logging.warning("Daily database backup missed for %s. Database writes continue: %s", day, failure)
                if logs := getattr(self, "operationalLogs", None):
                    logs.write("startup", f"Daily database backup missed for {day}. Writes continue. Check the backups folder and terminal.")
            elif stagedPath:
                try:
                    pruneDailyBackups(backupPath)
                except OSError as error:
                    logging.warning("Daily backup saved but rotation failed: %s", error)
            return result
        finally:
            if stagedPath:
                self.removeDailyBackupCandidate(stagedPath)

    def stageDailyBackup(self, databasePath, backupPath):
        for attempt in range(2):
            stagedPath = None
            try:
                if backupPath.is_symlink():
                    raise OSError("Daily backup path is a symbolic link")
                if backupPath.exists():
                    with closing(sqlite3.connect(backupPath.as_uri() + "?mode=ro", uri=True)) as existing:
                        verifyDailyBackup(existing, existingCopy=True)
                    return None, None
                backupPath.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(prefix=".daily-backup-", suffix=".tmp",
                                                 dir=backupPath.parent, delete=False) as staging:
                    stagedPath = Path(staging.name)
                backupDatabaseBeforeWrite(databasePath, stagedPath)
                return stagedPath, None
            except (OSError, sqlite3.Error) as error:
                if stagedPath:
                    self.removeDailyBackupCandidate(stagedPath)
                if attempt == 1:
                    return None, error

    def removeDailyBackupCandidate(self, path):
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            logging.warning("Unable to remove a private daily backup candidate: %s", error)

    def operationIdentity(self):
        if self.auditOperation is None:
            self.auditOperation = str(uuid4())
        return self.auditOperation

    def flushUserLogs(self):
        messages = getattr(self, "pendingUserLogs", [])
        self.pendingUserLogs = []
        logs = getattr(self, "operationalLogs", None)
        if logs:
            for message in messages:
                logs.write("userManagement", message)

    def __exit__(self, *arguments):
        try:
            result = super().__exit__(*arguments)
            if arguments[0] is None:
                self.flushUserLogs()
            return result
        finally:
            self.pendingUserLogs = []
            self.auditOperation = None
            self.dailyBackupWriteStarted = False

    def commit(self):
        try:
            result = super().commit()
            self.flushUserLogs()
            return result
        finally:
            self.auditOperation = None
            self.dailyBackupWriteStarted = False

    def rollback(self):
        try:
            self.pendingUserLogs = []
            return super().rollback()
        finally:
            self.auditOperation = None
            self.dailyBackupWriteStarted = False


def requireLedger(connection):
    if not isinstance(connection, LedgerConnection) or not connection.ledgerId:
        raise ValidationError("Authorized ledger context is required")
    if connection.actorKind == "user":
        authorized = connection.execute("""SELECT 1 FROM users u JOIN ledgerAccess a ON a.userId = u.id
            WHERE u.id = ? AND a.ledgerId = ? AND u.enabled = 1 AND u.passwordSetupRequired = 0 AND a.enabled = 1""", (connection.actorId, connection.ledgerId)).fetchone()
        if not authorized:
            raise ValidationError("Ledger access is no longer available")
    return connection.ledgerId


def validateLedgerName(name):
    if not isinstance(name, str):
        raise ValidationError("Ledger name is required")
    invalidCharacters = any(unicodedata.category(character) in {"Cc", "Cf", "Cs"} for character in name)
    name = name.strip()
    if not 1 <= len(name) <= 100 or invalidCharacters:
        raise ValidationError("Ledger name must contain 1 through 100 characters without control characters")
    return name


def renameLedger(connection, name):
    requireLedger(connection)
    name = validateLedgerName(name)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.actorKind == "user":
            requireOwnerActor(connection)
        connection.execute("UPDATE ledgers SET name = ? WHERE id = currentLedgerId()", (name,))
    return name


def installLedgerContext(connection):
    connection.create_function("currentLedgerId", 0, lambda: requireLedger(connection))
    connection.create_function("auditActorKind", 0, lambda: connection.actorKind)
    connection.create_function("auditActorId", 0, lambda: str(connection.actorId))
    connection.create_function("auditActorLabel", 0, lambda: connection.actorLabel)
    connection.create_function("auditOperationId", 0, connection.operationIdentity)
    # Legacy schema-33 copies may still contain their browser registry trigger.
    connection.create_function("rememberBrowserId", 3, lambda *_: None)
    if connection.execute("PRAGMA user_version").fetchone()[0] < 22:
        return
    connection.execute("CREATE TEMP VIEW IF NOT EXISTS scopedusers AS SELECT u.*, a.role FROM users u JOIN ledgerAccess a ON a.userId = u.id WHERE a.ledgerId = currentLedgerId()")
    for table in ledgerTables:
        connection.execute(f"CREATE TEMP VIEW IF NOT EXISTS scoped{table} AS SELECT * FROM main.{table} WHERE ledgerId = currentLedgerId()")
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'savingsGoals'").fetchone():
        connection.execute("""CREATE TEMP VIEW IF NOT EXISTS scopedsavingsGoals AS
            SELECT * FROM main.savingsGoals WHERE ledgerId = currentLedgerId()""")


def bindLedger(connection, ledgerId, actorKind="system", actorId="cli", actorLabel="Command line"):
    if not ledgerId or not connection.execute("SELECT 1 FROM ledgers WHERE id = ?", (ledgerId,)).fetchone():
        raise ValidationError("Ledger does not exist")
    connection.ledgerId = ledgerId
    connection.actorKind, connection.actorId, connection.actorLabel = actorKind, actorId, actorLabel
    return connection


def bindInitialLedger(connection):
    """Trusted single-ledger CLI setup only; never use to authorize a request."""
    ledgers = connection.execute("SELECT id FROM ledgers").fetchall()
    if len(ledgers) != 1:
        raise ValidationError("Single-ledger management requires exactly one ledger")
    return bindLedger(connection, ledgers[0]["id"])


def connectInitialLedgerDatabase(databasePath):
    connection = connectDatabase(databasePath)
    try:
        return bindInitialLedger(connection)
    except Exception:
        connection.close()
        raise


def migrateToVersion22(connection):
    """Rebuild once under an exclusive write transaction; preserve historical IDs."""
    connection.commit()
    connection.execute("PRAGMA foreign_keys = OFF")
    # TEMP views refer to the final schema; remove them while tables are rebuilt.
    for table in ledgerTables:
        connection.execute(f"DROP VIEW IF EXISTS temp.scoped{table}")
    try:
        connection.execute("BEGIN IMMEDIATE")
        tableSql = {row["name"]: row["sql"] for row in connection.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'")}
        schemaObjects = connection.execute("SELECT type, name, sql FROM sqlite_master WHERE type IN ('index', 'trigger') AND sql IS NOT NULL").fetchall()
        sequences = dict(connection.execute("SELECT name, seq FROM sqlite_sequence"))
        oldUsers = connection.execute("SELECT * FROM users").fetchall()
        initialOwner = next((user for user in oldUsers if user["role"] == "owner"), None)
        ledgerId = str(uuid4())
        connection.execute("CREATE TABLE ledgers (id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL CHECK(length(trim(name)) > 0))")
        connection.execute("INSERT INTO ledgers VALUES (?, ?)", (ledgerId, f"{initialOwner['username']}’s Finances" if initialOwner else "Finances"))
        references = {
            "categories": (("parentCategoryId", "categories"),),
            "transactions": (("accountId", "accounts"), ("categoryId", "categories")),
            "transactionTemplates": (("accountId", "accounts"), ("categoryId", "categories")),
            "sinkingFundPlans": (("templateId", "transactionTemplates"),),
            "flexibleCategoryBudgets": (("categoryId", "categories"),),
            "expectedIncomePlans": (("templateId", "transactionTemplates"),),
            "plannedCreditPayments": (("accountId", "accounts"),),
            "simulatorRows": (("planId", "simulatorPlans"), ("fromAccountId", "accounts"), ("toAccountId", "accounts"), ("categoryId", "categories"), ("executedTransactionId", "transactions")),
            "pendingSubmissions": (("integrationId", "integrationSecrets"), ("transactionId", "transactions")),
        }
        for table in ledgerTables:
            definition = tableSql[table]
            definition = re.sub(r"CREATE TABLE(?: IF NOT EXISTS)?\s+\"?" + table + r"\"?", f"CREATE TABLE {table}Version22", definition, count=1, flags=re.I)
            # Names are unique per ledger, while integration secret values stay global.
            if table in {"accounts", "categories", "transactionTemplates"}:
                definition = definition.replace("name TEXT NOT NULL UNIQUE", "name TEXT NOT NULL")
            if table == "accounts":
                definition = definition.replace("systemIdentity TEXT UNIQUE", "systemIdentity TEXT")
            if table == "applicationSettings":
                definition = definition.replace("key TEXT PRIMARY KEY", "key TEXT NOT NULL")
            opening = definition.index("(") + 1
            definition = definition[:opening] + "ledgerId TEXT NOT NULL DEFAULT (currentLedgerId()) REFERENCES ledgers(id), " + definition[opening:]
            extra = []
            if table == "applicationSettings":
                extra.append("PRIMARY KEY (ledgerId, key)")
            else:
                extra.append("UNIQUE (ledgerId, id)")
            if table in {"accounts", "categories", "transactionTemplates"}:
                extra.append("UNIQUE (ledgerId, name)")
            if table == "accounts":
                extra.append("UNIQUE (ledgerId, systemIdentity)")
            if table == "integrationSecrets":
                opening = definition.index("(") + 1
                definition = definition[:opening] + "revoked INTEGER NOT NULL DEFAULT 0 CHECK (revoked IN (0, 1) AND (revoked = 0 OR active = 0)), " + definition[opening:]
            if table == "pendingSubmissions":
                # Manual request IDs must be unique within, rather than across, ledgers.
                definition = definition.replace("UNIQUE(source, submissionId)", "UNIQUE(ledgerId, source, submissionId)")
            for column, parent in references.get(table, ()):
                extra.append(f"FOREIGN KEY (ledgerId, {column}) REFERENCES {parent}(ledgerId, id)")
            closing = definition.rfind(")")
            definition = definition[:closing] + ", " + ", ".join(extra) + definition[closing:]
            connection.execute(definition)
            columns = [row["name"] for row in connection.execute(f"PRAGMA table_info({table})")]
            columnSql = ", ".join(f'"{column}"' for column in columns)
            connection.execute(f"INSERT INTO {table}Version22 ({columnSql}, ledgerId) SELECT {columnSql}, ? FROM {table}", (ledgerId,))
            if table == "integrationSecrets":
                connection.execute("UPDATE integrationSecretsVersion22 SET revoked = 1 WHERE active = 0")
        connection.execute("CREATE TABLE usersVersion22 (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL, usernameKey TEXT NOT NULL UNIQUE, passwordHash TEXT NOT NULL, authVersion INTEGER NOT NULL DEFAULT 1, lastLoginAt TEXT)")
        connection.execute("INSERT INTO usersVersion22 (id, username, usernameKey, passwordHash, authVersion) SELECT id, username, usernameKey, passwordHash, authVersion FROM users")
        for row in schemaObjects:
            connection.execute(f'DROP {row["type"]} "{row["name"]}"')
        for table in (*ledgerTables, "users"):
            connection.execute(f"DROP TABLE {table}")
        for table in (*ledgerTables, "users"):
            connection.execute(f"ALTER TABLE {table}Version22 RENAME TO {table}")
        connection.execute("CREATE TABLE ledgerAccess (userId INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, ledgerId TEXT NOT NULL REFERENCES ledgers(id), role TEXT NOT NULL CHECK(role IN ('owner', 'auditor')), PRIMARY KEY(userId, ledgerId))")
        connection.execute("CREATE UNIQUE INDEX oneOwnerPerLedger ON ledgerAccess(ledgerId) WHERE role = 'owner'")
        connection.executemany("INSERT INTO ledgerAccess VALUES (?, ?, ?)", ((user["id"], ledgerId, user["role"]) for user in oldUsers))
        for row in schemaObjects:
            statement = row["sql"]
            if row["name"] == "manualSubmissionIdentity":
                statement = statement.replace("(submissionId)", "(ledgerId, submissionId)")
            connection.execute(statement)
        for table, seq in sequences.items():
            connection.execute("UPDATE sqlite_sequence SET seq = max(seq, ?) WHERE name = ?", (seq, table))
        connection.execute("CREATE TABLE auditEvents (id INTEGER PRIMARY KEY AUTOINCREMENT, ledgerId TEXT NOT NULL REFERENCES ledgers(id), changedAt TEXT NOT NULL, actorKind TEXT NOT NULL, actorId TEXT NOT NULL, actorLabel TEXT NOT NULL, action TEXT NOT NULL, recordType TEXT NOT NULL, recordId TEXT NOT NULL, beforeValues TEXT, afterValues TEXT)")
        connection.execute("CREATE INDEX auditLedgerIndex ON auditEvents(ledgerId, id)")
        installAuditTriggers(connection)
        for table in ledgerTables:
            connection.execute(f"CREATE INDEX {table}LedgerIndex ON {table}(ledgerId)")
            # Prevent moving objects into another ledger even through a low-level write.
            connection.execute(f"CREATE TRIGGER {table}LedgerImmutable BEFORE UPDATE OF ledgerId ON {table} WHEN NEW.ledgerId != OLD.ledgerId BEGIN SELECT RAISE(ABORT, 'Ledger assignment is immutable'); END")
            # Even an accidentally unscoped write cannot modify another ledger.
            for action, prefix in (("INSERT", "NEW"), ("UPDATE", "OLD"), ("DELETE", "OLD")):
                connection.execute(f"CREATE TRIGGER {table}WriteScope{action} BEFORE {action} ON {table} WHEN {prefix}.ledgerId != currentLedgerId() BEGIN SELECT RAISE(ABORT, 'Record does not exist'); END")
        if connection.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Ledger migration foreign key verification failed")
        connection.execute("PRAGMA user_version = 22")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys = ON")
        installLedgerContext(connection)


def migrateToVersion23(connection):
    """Keep membership identity while making Auditor access reversible."""
    with connection:
        connection.execute("ALTER TABLE ledgerAccess ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1) AND (role != 'owner' OR enabled = 1))")
        connection.execute("PRAGMA user_version = 23")


def migrateToVersion24(connection):
    """Administrative login status is distinct from cooldown and membership access."""
    with connection:
        connection.execute("ALTER TABLE users ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))")
        connection.execute("PRAGMA user_version = 24")


def migrateToVersion25(connection):
    """Retain legacy audit rows; new writes carry reliable operation grouping."""
    with connection:
        connection.execute("ALTER TABLE auditEvents ADD COLUMN operationId TEXT")
        triggerNames = [f"audit{table}{action}" for table in ledgerTables for action in ("INSERT", "UPDATE", "DELETE")]
        triggerNames.extend(("auditLedgerName", "auditEventsNoUPDATE", "auditEventsNoDELETE"))
        for triggerName in triggerNames:
            connection.execute(f'DROP TRIGGER IF EXISTS "{triggerName}"')
        for action in ("INSERT", "UPDATE"):
            connection.execute(f"DROP TRIGGER transferLedger{action}")
        installAuditTriggers(connection)
        connection.execute("CREATE INDEX auditOperationIndex ON auditEvents(ledgerId, operationId)")
        connection.execute("PRAGMA user_version = 25")


def migrateToVersion26(connection):
    """Planning experiments persist normally without generating new audit records."""
    with connection:
        for table in ("simulatorPlans", "simulatorRows"):
            for action in ("INSERT", "UPDATE", "DELETE"):
                connection.execute(f'DROP TRIGGER IF EXISTS "audit{table}{action}"')
        connection.execute("PRAGMA user_version = 26")


def installTableAuditTriggers(connection, tables):
    hasOperations = any(row["name"] == "operationId" for row in connection.execute("PRAGMA table_info(auditEvents)"))
    operationColumn = ", operationId" if hasOperations else ""
    operationValue = ", auditOperationId()" if hasOperations else ""
    for table in tables:
        # Simulator-only saves are disposable planning, not ledger activity.
        # Real ledger writes from the Simulator still use the transaction triggers.
        if table in {"simulatorPlans", "simulatorRows"}:
            continue
        columns = [row["name"] for row in connection.execute(f"PRAGMA table_info({table})") if row["name"] not in {"secret", "ledgerId"}]
        # Pending payloads contain financial fields, never integration credentials.
        def rowJson(prefix):
            entries = [
                f"'{column}', json({prefix}.{column})" if column == "selectedBudgetItems" else f"'{column}', {prefix}.{column}"
                for column in columns
            ]
            if hasOperations and table == "transactions":
                entries.extend([
                    f"'accountName', (SELECT name FROM accounts WHERE ledgerId = {prefix}.ledgerId AND id = {prefix}.accountId)",
                    f"'categoryName', (SELECT name FROM categories WHERE ledgerId = {prefix}.ledgerId AND id = {prefix}.categoryId)",
                    f"'reportingRole', (SELECT reportingRole FROM categories WHERE ledgerId = {prefix}.ledgerId AND id = {prefix}.categoryId)",
                ])
            if table == "savingsGoals":
                entries.append(f"'accountName', (SELECT name FROM accounts WHERE ledgerId = {prefix}.ledgerId AND id = {prefix}.accountId)")
            return "json_object(" + ", ".join(entries) + ")"
        for action, prefix in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
            recordKey = "key" if table == "applicationSettings" else "id"
            before = "NULL" if action == "INSERT" else rowJson("OLD")
            after = "NULL" if action == "DELETE" else rowJson("NEW")
            condition = ""
            if hasOperations and table == "transactions" and action == "UPDATE":
                # The insert identity trigger changes no financial or user-visible field.
                condition = " WHEN " + " OR ".join(f"OLD.{column} IS NOT NEW.{column}" for column in columns if column != "eventIdentity")
            connection.execute(f"""CREATE TRIGGER audit{table}{action} AFTER {action} ON {table}{condition}
                BEGIN INSERT INTO auditEvents (ledgerId, changedAt, actorKind, actorId, actorLabel, action, recordType, recordId, beforeValues, afterValues{operationColumn})
                VALUES ({prefix}.ledgerId, strftime('%Y-%m-%dT%H:%M:%fZ','now'), auditActorKind(), auditActorId(), auditActorLabel(), '{action.lower()}', '{table}', {prefix}.{recordKey}, {before}, {after}{operationValue}); END""")

def installAuditTriggers(connection):
    installTableAuditTriggers(connection, ledgerTables)
    hasOperations = any(row["name"] == "operationId" for row in connection.execute("PRAGMA table_info(auditEvents)"))
    operationColumn = ", operationId" if hasOperations else ""
    operationValue = ", auditOperationId()" if hasOperations else ""
    connection.execute(f"""CREATE TRIGGER auditLedgerName AFTER UPDATE OF name ON ledgers
        WHEN OLD.name != NEW.name BEGIN
        INSERT INTO auditEvents (ledgerId, changedAt, actorKind, actorId, actorLabel, action, recordType, recordId, beforeValues, afterValues{operationColumn})
        VALUES (NEW.id, strftime('%Y-%m-%dT%H:%M:%fZ','now'), auditActorKind(), auditActorId(), auditActorLabel(), 'update', 'ledgers', NEW.id, json_object('name', OLD.name), json_object('name', NEW.name){operationValue}); END""")
    for action in ("INSERT", "UPDATE"):
        connection.execute(f"""CREATE TRIGGER transferLedger{action} BEFORE {action} ON transactions
            WHEN NEW.transferId IS NOT NULL AND EXISTS
                (SELECT 1 FROM transactions WHERE transferId = NEW.transferId AND ledgerId != NEW.ledgerId)
            BEGIN SELECT RAISE(ABORT, 'Transfer cannot cross ledgers'); END""")
    for action in ("UPDATE", "DELETE"):
        connection.execute(f"CREATE TRIGGER auditEventsNo{action} BEFORE {action} ON auditEvents BEGIN SELECT RAISE(ABORT, 'Audit events are append-only'); END")


def setIntegrationState(connection, secretId, enabled):
    requireLedger(connection)
    with connection:
        secret = connection.execute("SELECT revoked, credentialAvailable FROM scopedintegrationSecrets WHERE id = ?", (secretId,)).fetchone()
        if not secret:
            raise ValidationError("Integration secret does not exist")
        if secret["revoked"]:
            raise ValidationError("Revoked integration secrets cannot be enabled or disabled")
        if enabled and not secret["credentialAvailable"]:
            raise ValidationError("Exported integration keys have no credential; create a new key")
        connection.execute("UPDATE integrationSecrets SET active = ? WHERE ledgerId = currentLedgerId() AND id = ?", (int(enabled), secretId))


def exportLedgerDatabase(sourceConnection, destinationPath):
    """Copy a consistent authorized subset into fresh pages, never redact a full DB."""
    ledgerId = requireLedger(sourceConnection)
    if sourceConnection.in_transaction:
        raise ValidationError("Finish the current write before exporting")
    destinationPath = Path(destinationPath)
    if destinationPath.exists():
        raise ValidationError("Export destination must be a new file")
    with tempfile.TemporaryDirectory(prefix="npf-ledger-export-") as directory:
        snapshot = sqlite3.connect(Path(directory) / "snapshot.db")
        destination = None
        try:
            sourceConnection.backup(snapshot)
            snapshot.row_factory = sqlite3.Row
            owners = snapshot.execute("""SELECT a.userId, u.enabled, u.passwordSetupRequired
                FROM ledgerAccess a JOIN users u ON u.id = a.userId WHERE a.ledgerId = ? AND a.role = 'owner'""", (ledgerId,)).fetchall()
            if len(owners) != 1:
                raise ValidationError("Export requires exactly one Owner")
            owner = owners[0]
            if sourceConnection.actorKind == "user" and (
                owner["userId"] != sourceConnection.actorId or not owner["enabled"] or owner["passwordSetupRequired"]
            ):
                raise ValidationError("Owner access required")
            # Retain creator identities even after their memberships are removed.
            userSelection = "SELECT userId FROM ledgerAccess WHERE ledgerId = ? UNION SELECT creatorUserId FROM integrationSecrets WHERE ledgerId = ?"
            destination = sqlite3.connect(destinationPath)
            definitions = snapshot.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY type = 'table' DESC").fetchall()
            allowedTables = ("browserRecordIds", "browserSessions", "recoveryEligibility", "passwordRecoveryLinks", "passwordRecoveryAttempts", "pushConfiguration", "pushSubscriptions", *ledgerTables, "savingsGoals", "ledgers", "users", "ledgerAccess", "auditEvents", "sharingInvitations", "ownershipTransfers", "invitationAttempts", "userEvents", "verificationChallenges", "verificationState", "verificationSendAttempts", "registrationAttempts")
            for definition in definitions:
                if definition["type"] == "table" and definition["name"] in allowedTables:
                    destination.execute(definition["sql"])
            for table in allowedTables:
                # Invitation recipients have not consented to membership in the copy.
                # Keep these tables empty, but retain their schema for standalone startup.
                if table in {"browserSessions", "recoveryEligibility", "passwordRecoveryLinks", "passwordRecoveryAttempts", "pushConfiguration", "pushSubscriptions", "sharingInvitations", "ownershipTransfers", "invitationAttempts", "registrationAttempts"}:
                    continue
                if table == "users":
                    rows = snapshot.execute(f"SELECT * FROM users WHERE id IN ({userSelection})", (ledgerId, ledgerId)).fetchall()
                elif table in {"userEvents", "verificationChallenges", "verificationState", "verificationSendAttempts"}:
                    rows = snapshot.execute(f"SELECT * FROM {table} WHERE userId IN ({userSelection})", (ledgerId, ledgerId)).fetchall()
                else:
                    column = "id" if table == "ledgers" else "ledgerId"
                    rows = snapshot.execute(f"SELECT * FROM {table} WHERE {column} = ? ORDER BY rowid", (ledgerId,)).fetchall()
                if rows:
                    columnNames = ", ".join(f'"{column}"' for column in rows[0].keys())
                    placeholders = ", ".join("?" for _ in rows[0])
                    copiedRows = []
                    for row in rows:
                        copiedRow = dict(row)
                        # Omit credentials BEFORE insertion: deleted SQLite bytes may survive.
                        if table == "users":
                            copiedRow.update(passwordHash="", passwordSetupRequired=1)
                        elif table == "integrationSecrets":
                            copiedRow.update(secret=None, credentialAvailable=0)
                        copiedRows.append(tuple(copiedRow.values()))
                    destination.executemany(f"INSERT INTO {table} ({columnNames}) VALUES ({placeholders})", copiedRows)
                    copied = destination.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    if copied != len(rows):
                        raise RuntimeError("Export row preservation failed")
            for definition in definitions:
                if definition["type"] in {"index", "trigger"} and definition["tbl_name"] in allowedTables:
                    destination.execute(definition["sql"])
            createDailyBackupState(destination)
            createDeviceLabelTable(destination)
            destination.execute(f"PRAGMA user_version = {schemaVersion}")
            if destination.execute("PRAGMA foreign_key_check").fetchone() or destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Export database integrity verification failed")
            destination.commit()
        except Exception:
            if destination is not None:
                destination.close()
                destination = None
            destinationPath.unlink(missing_ok=True)
            raise
        finally:
            snapshot.close()
            if destination is not None:
                destination.close()


# Recorded snapshots take precedence over current-category fallbacks for legacy rows.
auditGroupSql = """WITH sourceEvents AS (
    SELECT *, rowid AS auditOrder
    FROM auditEvents WHERE ledgerId = currentLedgerId()
        AND NOT (recordType = 'transactions' AND action = 'update'
            AND beforeValues IS NOT NULL AND afterValues IS NOT NULL
            AND json_extract(beforeValues, '$.eventIdentity') IS NOT json_extract(afterValues, '$.eventIdentity')
            AND json_remove(beforeValues, '$.eventIdentity') = json_remove(afterValues, '$.eventIdentity'))
), approvalLinks AS (
    SELECT p.id AS approvalId, t.id AS transactionEventId,
        COALESCE(json_extract(p.afterValues, '$.kind'), 'transaction') AS kind,
        t.afterValues AS transactionValues
    FROM sourceEvents p JOIN sourceEvents t ON t.recordType = 'transactions' AND t.action = 'insert'
        AND t.auditOrder < p.auditOrder AND t.actorKind = p.actorKind AND t.actorId = p.actorId AND t.actorLabel = p.actorLabel
    WHERE p.recordType = 'pendingSubmissions' AND p.action = 'update'
        AND json_extract(p.beforeValues, '$.status') = 'Pending' AND json_extract(p.afterValues, '$.status') = 'Approved'
        AND ((p.operationId IS NOT NULL AND t.operationId = p.operationId)
            OR (p.operationId IS NULL AND t.operationId IS NULL AND NOT EXISTS (
                SELECT 1 FROM sourceEvents intervening WHERE intervening.recordType = 'transactions'
                    AND intervening.recordId = t.recordId AND intervening.auditOrder > t.auditOrder AND intervening.auditOrder < p.auditOrder)))
        AND ((COALESCE(json_extract(p.afterValues, '$.kind'), 'transaction') = 'transaction'
                AND json_type(p.afterValues, '$.transactionId') IN ('integer', 'text')
                AND t.recordId = CAST(json_extract(p.afterValues, '$.transactionId') AS TEXT)
                AND json_extract(t.afterValues, '$.transferId') IS NULL)
            OR (json_extract(p.afterValues, '$.kind') = 'transfer'
                AND json_extract(p.afterValues, '$.transferId') IS NOT NULL
                AND json_extract(t.afterValues, '$.transferId') = json_extract(p.afterValues, '$.transferId')))
), validApprovals AS (
    SELECT approvalId FROM approvalLinks l
    WHERE NOT EXISTS (SELECT 1 FROM approvalLinks candidate JOIN approvalLinks other
        ON other.transactionEventId = candidate.transactionEventId AND other.approvalId != candidate.approvalId
        WHERE candidate.approvalId = l.approvalId)
    GROUP BY approvalId
    HAVING (MIN(kind) = 'transaction' AND COUNT(*) = 1)
        OR (MIN(kind) = 'transfer' AND COUNT(*) = 2
            AND COUNT(DISTINCT json_extract(transactionValues, '$.accountId')) = 2
            AND COUNT(DISTINCT json_extract(transactionValues, '$.date')) = 1
            AND COUNT(json_extract(transactionValues, '$.date')) = 2
            AND COUNT(DISTINCT json_extract(transactionValues, '$.description')) = 1
            AND COUNT(json_extract(transactionValues, '$.description')) = 2
            AND SUM(json_extract(transactionValues, '$.categoryId') IS NOT NULL) = 0
            AND SUM(json_type(transactionValues, '$.amountCents') = 'integer') = 2
            AND MIN(json_extract(transactionValues, '$.amountCents')) = -MAX(json_extract(transactionValues, '$.amountCents'))
            AND MIN(json_extract(transactionValues, '$.amountCents')) < 0
            AND MAX(json_extract(transactionValues, '$.amountCents')) > 0)
), approvalMembers AS (
    SELECT approvalId, approvalId AS eventId FROM validApprovals
    UNION ALL
    SELECT l.approvalId, l.transactionEventId FROM approvalLinks l JOIN validApprovals v USING (approvalId)
), eventKeys AS (
    SELECT e.*, CASE WHEN a.approvalId IS NOT NULL THEN 'approval:' || a.approvalId
        WHEN operationId IS NOT NULL AND recordType = 'transactions'
            AND COALESCE(json_extract(afterValues, '$.transferId'), json_extract(beforeValues, '$.transferId')) IS NOT NULL
        THEN 'transfer:' || operationId || ':' || COALESCE(json_extract(afterValues, '$.transferId'), json_extract(beforeValues, '$.transferId'))
        ELSE 'event:' || id END AS groupKey
    FROM sourceEvents e LEFT JOIN approvalMembers a ON a.eventId = e.id
), eventGroups AS (
    SELECT groupKey, MAX(auditOrder) AS lastId, MAX(changedAt) AS lastChangedAt FROM eventKeys GROUP BY groupKey
) """


def auditSnapshotValues(snapshot, transaction=False, currentCategories=None, preferences=None):
    if snapshot is None:
        return None
    values = {}
    currentCategory = (currentCategories or {}).get(snapshot.get("categoryId")) if transaction else None
    currentName = currentCategory is not None and snapshot.get("categoryName") is None
    currentRole = currentCategory is not None and not snapshot.get("reportingRole") and not snapshot.get("transferId")
    if currentName or currentRole:
        # Enrich only the presentation copy, never rewrite historical audit snapshots.
        snapshot = dict(snapshot)
        if currentName:
            snapshot["categoryName"] = currentCategory["name"]
        if currentRole:
            snapshot["reportingRole"] = currentCategory["reportingRole"]
    hiddenFields = {"id", "eventToken", "eventIdentity", "transferId", "operationId", "authVersion", "integrationId", "transactionId", "executedTransactionId", "movedEventToken", "originalContent", "reviewContent", "movedSnapshot", "revision"}
    booleanFields = {"active", "enabled", "accessEnabled", "loginEnabled", "pinned", "pinnedForSelection", "offerReimbursement", "prefillAmount", "executed", "revoked", "ignoreExpectedIncome", "autoIncoming", "coverShortfalls"}
    labels = {"accountName": "Account", "categoryName": "Category", "accessEnabled": "Ledger access", "loginEnabled": "Login", "name": "Name", "username": "Username", "role": "Role", "amountCents": "Amount", "enteredAmountCents": "Amount", "savedCents": "Saved amount", "roundingCents": "Round target up to", "accountId": "Account reference", "categoryId": "Category reference", "fromAccountId": "From Account reference", "toAccountId": "To Account reference", "originalRole": "Original reporting role"}
    for field, value in snapshot.items():
        if (transaction and field == "reportingRole") or field in hiddenFields or any(word in field.casefold() for word in ("secret", "password", "token")):
            continue
        if field == "accountId" and snapshot.get("accountName") is not None:
            continue
        if field == "categoryId" and snapshot.get("categoryName") is not None:
            continue
        label = labels.get(field, re.sub(r"([a-z])([A-Z])", r"\1 \2", field.removesuffix("Cents")).capitalize())
        if transaction and field == "amountCents":
            role = snapshot.get("reportingRole")
            if not snapshot.get("transferId") and role == "expense":
                value = -value
            elif not role or snapshot.get("transferId"):
                label = "Ledger amount"
        if field == "selectedBudgetItems":
            label = "Budget items"
            if value is None:
                formatted = "—"
            else:
                selection = json.loads(value) if isinstance(value, str) else value
                formatted = ", ".join(name + (" (removed)" if key.startswith("removed:") else "")
                                      for key, name in selection.items())
        elif value is None:
            formatted = "—"
        elif field.endswith("Cents") and type(value) is int:
            formatted = formatLedgerMoney(value, preferences)
        elif field in booleanFields:
            formatted = "Yes" if value else "No"
            if field in {"enabled", "accessEnabled", "loginEnabled", "active"}:
                formatted = "Enabled" if value else "Disabled"
        elif field == "revoked":
            formatted = "Revoked" if value else "Not revoked"
        else:
            formatted = str(value)
        values[label] = formatted
    return values


def auditTransferValues(snapshots, preferences=None):
    if not snapshots:
        return None
    valid = (len(snapshots) == 2 and all(type(row.get("amountCents")) is int for row in snapshots)
             and sum(row["amountCents"] for row in snapshots) == 0
             and snapshots[0].get("accountId") != snapshots[1].get("accountId")
             and snapshots[0].get("date") == snapshots[1].get("date")
             and snapshots[0].get("description") == snapshots[1].get("description")
             and all(row.get("categoryId") is None for row in snapshots))
    source = next((row for row in snapshots if row.get("amountCents", 0) < 0), None)
    destination = next((row for row in snapshots if row.get("amountCents", 0) > 0), None)
    if not valid or not source or not destination:
        # Do not silently hide malformed history when a low-level write bypassed validation.
        return {f"Ledger row {index}": "; ".join(f"{key}: {value}" for key, value in auditSnapshotValues(row, transaction=True).items()) for index, row in enumerate(snapshots, 1)}
    return {"From Account": source.get("accountName") or f"Recorded reference {source['accountId']}",
            "To Account": destination.get("accountName") or f"Recorded reference {destination['accountId']}",
            "Date": source["date"], "Description": source["description"], "Amount": formatLedgerMoney(destination["amountCents"], preferences)}


def auditPendingValues(snapshot, currentCategories, currentAccounts, preferences=None):
    if snapshot is None:
        return None
    values = {"Status": snapshot.get("status", "—"), "Source": str(snapshot.get("source", "integration")).capitalize()}
    # Each side shows its saved review, falling back to the original submission.
    # Internal retry/version fields and private source snapshots are not viewer fields.
    try:
        content = json.loads(snapshot.get("reviewContent") or snapshot.get("originalContent") or "null")
    except (ValueError, TypeError):
        content = None
    if not isinstance(content, dict):
        return {**values, "Proposal": "Unavailable"}
    for field, label in (("date", "Date"), ("description", "Description")):
        if field in content:
            values[label] = str(content[field])
    if snapshot.get("kind") == "goal":
        values["Savings Goal reference"] = str(content.get("goalId", "—"))
        references = ()
    elif snapshot.get("kind") == "transfer":
        references = (("fromAccountId", "From Account", currentAccounts), ("toAccountId", "To Account", currentAccounts))
    else:
        references = (("accountId", "Account", currentAccounts), ("categoryId", "Category", currentCategories))
    for field, label, records in references:
        reference = content.get(field)
        record = records.get(reference) if type(reference) is int or isRecordUuid(reference) else None
        values[label] = record["name"] if record is not None else f"Recorded reference {reference}" if type(reference) is int or isRecordUuid(reference) else "—"
    try:
        values["Amount"] = formatLedgerMoney(parseMoneyCents(content["amount"]), preferences) if "amount" in content else "—"
    except (ValidationError, TypeError, ValueError):
        values["Amount"] = "Invalid recorded amount"
    if snapshot.get("pinned"):
        values["Pinned"] = "Yes"
    return values


def auditDisplayEvent(events, currentCategories=None, currentAccounts=None, preferences=None):
    last = events[-1]
    combined = len(events) > 1 and last["groupKey"].startswith("transfer:")
    approval = last["groupKey"].startswith("approval:")
    if approval:
        approved = json.loads(last["afterValues"])
        before = auditPendingValues(json.loads(last["beforeValues"]), currentCategories or {}, currentAccounts or {}, preferences)
        transactionSnapshots = [json.loads(row["afterValues"]) for row in events if row["recordType"] == "transactions"]
        transfer = approved.get("kind") == "transfer"
        details = auditTransferValues(transactionSnapshots, preferences) if transfer else auditSnapshotValues(transactionSnapshots[0], transaction=True, currentCategories=currentCategories, preferences=preferences)
        after = {"Status": "Approved", "Source": before["Source"], **details}
        if "Pinned" in after:
            before.setdefault("Pinned", "No")
        action = "Approved"
        recordType = "Pending transfer" if transfer else "Pending transaction"
    elif combined:
        before = auditTransferValues([json.loads(row["beforeValues"]) for row in events if row["beforeValues"]], preferences)
        after = auditTransferValues([json.loads(row["afterValues"]) for row in events if row["afterValues"]], preferences)
        action = "Updated" if before is not None and after is not None else "Created" if after is not None else "Deleted"
        recordType = "Transfer / Payment"
    else:
        before = auditSnapshotValues(json.loads(last["beforeValues"]) if last["beforeValues"] else None, transaction=last["recordType"] == "transactions", currentCategories=currentCategories, preferences=preferences)
        after = auditSnapshotValues(json.loads(last["afterValues"]) if last["afterValues"] else None, transaction=last["recordType"] == "transactions", currentCategories=currentCategories, preferences=preferences)
        action = {"insert": "Created", "create": "Created", "update": "Updated", "delete": "Deleted", "remove": "Removed", "rename": "Renamed", "password-reset": "Password reset", "access-enable": "Access enabled", "access-disable": "Access disabled", "login-enable": "Login enabled", "login-disable": "Login disabled"}.get(last["action"], last["action"].replace("-", " ").capitalize())
        recordType = {"transactions": "Transaction", "accounts": "Account", "categories": "Category", "users": "User", "ledgers": "Ledger", "sharingInvitations": "Invitation", "ownershipTransfers": "Ledger ownership", "ledgerAccess": "Ledger access", "applicationSettings": "Ledger setting", "transactionTemplates": "Template", "integrationSecrets": "Integration", "pendingSubmissions": "Pending entry", "simulatorPlans": "Simulator plan", "simulatorRows": "Simulator row", "sinkingFundPlans": "Recurring Budget item", "flexibleCategoryBudgets": "Flexible Budget", "expectedIncomePlans": "Expected Income", "plannedCreditPayments": "Planned Debt Payment", "savingsGoals": "Savings Goal"}.get(last["recordType"], last["recordType"])
        snapshots = [json.loads(last[field]) for field in ("beforeValues", "afterValues") if last[field]]
        if last["recordType"] == "pendingSubmissions":
            original = json.loads(last["beforeValues"]) if last["beforeValues"] else None
            updated = json.loads(last["afterValues"]) if last["afterValues"] else None
            if (updated or original).get("kind") == "goal":
                recordType = "Pending Savings Goal"
            before = auditPendingValues(original, currentCategories or {}, currentAccounts or {}, preferences)
            after = auditPendingValues(updated, currentCategories or {}, currentAccounts or {}, preferences)
            if original is None and updated is not None:
                action = "Submitted"
            elif original is not None and updated is not None:
                status = updated.get("status")
                if status != original.get("status") and status in {"Approved", "Rejected"}:
                    action = status
                elif any(original.get(field) != updated.get(field) for field in ("reviewContent", "reviewVersion")):
                    action = "Reviewed"
        if last["recordType"] == "transactions" and any(row.get("transferId") for row in snapshots):
            recordType = "Transfer row (legacy)" if last["operationId"] is None else "Transfer row (incomplete)"
    keys = list(dict.fromkeys([*(before or {}), *(after or {})]))
    # Approval compares the complete saved proposal with the created ledger event.
    changed = keys[:] if approval else [key for key in keys if before is None or after is None or before.get(key) != after.get(key)]
    # Keep the recorded description/name beside differences so the affected record is identifiable.
    for key in ("Username", "Name", "Description", "Owner username", "Recipient username"):
        if key in keys and key not in changed:
            changed.insert(0, key)
    if not changed:
        changed = keys
    userLabel = last["actorLabel"]
    if last["actorKind"] != "user":
        userLabel = f"{last['actorKind'].capitalize()}: {userLabel}"
    return {"dateTime": localTimestamp(last["changedAt"]), "user": userLabel, "action": action, "type": recordType,
            "oldValues": None if before is None else [{"label": key, "value": before.get(key, "—")} for key in changed],
            "newValues": None if after is None else [{"label": key, "value": after.get(key, "—")} for key in changed]}


def auditLogPage(connection, page="1", perPage="50"):
    requireLedger(connection)
    if not isinstance(page, str) or not re.fullmatch(r"[1-9][0-9]{0,8}", page):
        raise ValidationError("Audit page must be a positive whole number")
    if perPage not in {"10", "50", "100", "250"}:
        raise ValidationError("Items per page must be 10, 50, 100, or 250")
    pageNumber, pageSize = int(page), int(perPage)
    with connection:
        connection.execute("BEGIN")
        total = connection.execute(auditGroupSql + "SELECT COUNT(*) FROM eventGroups").fetchone()[0]
        lastPage = max(1, (total + pageSize - 1) // pageSize)
        pageNumber = min(pageNumber, lastPage)
        selectedEvents = connection.execute(auditGroupSql + """, selectedGroups AS (
            SELECT * FROM eventGroups ORDER BY lastChangedAt DESC, lastId DESC LIMIT ? OFFSET ?
        ) SELECT e.* FROM eventKeys e JOIN selectedGroups g ON g.groupKey = e.groupKey
          ORDER BY g.lastChangedAt DESC, g.lastId DESC, e.auditOrder""", (pageSize, (pageNumber - 1) * pageSize)).fetchall()
        groups = {}
        for event in selectedEvents:
            groups.setdefault(event["groupKey"], []).append(event)
        currentCategories = {row["id"]: row for row in connection.execute("SELECT id, name, reportingRole FROM scopedcategories")}
        currentAccounts = {row["id"]: row for row in connection.execute("SELECT id, name FROM scopedaccounts")}
        preferences = ledgerPreferences(connection)
        rows = [auditDisplayEvent(events, currentCategories, currentAccounts, preferences) for events in groups.values()]
    return {"rows": rows, "page": pageNumber, "perPage": pageSize, "total": total,
            "start": (pageNumber - 1) * pageSize + 1 if total else 0,
            "end": min(pageNumber * pageSize, total), "hasPrevious": pageNumber > 1, "hasNext": pageNumber < lastPage}


def migrateToVersion27(connection):
    """Sharing preserves identities; legacy keys are explicitly assigned to the Owner."""
    connection.commit()
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("DROP VIEW IF EXISTS temp.scopedusers")
    connection.execute("DROP VIEW IF EXISTS temp.scopedintegrationSecrets")
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("ALTER TABLE users ADD COLUMN passwordSetupRequired INTEGER NOT NULL DEFAULT 0 CHECK(passwordSetupRequired IN (0, 1))")
        connection.execute("""CREATE TABLE ledgerAccessNext (
            userId INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            ledgerId TEXT NOT NULL REFERENCES ledgers(id),
            role TEXT NOT NULL CHECK(role IN ('owner', 'member', 'auditor')),
            enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1) AND (role != 'owner' OR enabled = 1)),
            PRIMARY KEY(userId, ledgerId))""")
        connection.execute("INSERT INTO ledgerAccessNext SELECT userId, ledgerId, role, enabled FROM ledgerAccess")
        connection.execute("DROP TABLE ledgerAccess")
        connection.execute("ALTER TABLE ledgerAccessNext RENAME TO ledgerAccess")
        connection.execute("CREATE UNIQUE INDEX oneOwnerPerLedger ON ledgerAccess(ledgerId) WHERE role = 'owner'")
        # Owner transfer/deletion is deliberately not a supported sharing operation.
        connection.execute("""CREATE TRIGGER preserveOwnerAccess BEFORE UPDATE ON ledgerAccess
            WHEN OLD.role = 'owner' AND (NEW.role != OLD.role OR NEW.userId != OLD.userId OR NEW.ledgerId != OLD.ledgerId)
            BEGIN SELECT RAISE(ABORT, 'Owner membership is immutable'); END""")
        connection.execute("CREATE TRIGGER preserveOwnerMembership BEFORE DELETE ON ledgerAccess WHEN OLD.role = 'owner' BEGIN SELECT RAISE(ABORT, 'Owner membership cannot be deleted'); END")
        if connection.execute("""SELECT 1 FROM integrationSecrets k WHERE
            (SELECT COUNT(*) FROM ledgerAccess a WHERE a.ledgerId = k.ledgerId AND a.role = 'owner') != 1""").fetchone():
            raise ValidationError("Legacy key migration requires exactly one Owner per ledger")
        definition = connection.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'integrationSecrets'").fetchone()[0]
        definition = re.sub(r'CREATE TABLE(?: IF NOT EXISTS)?\s+"?integrationSecrets"?', 'CREATE TABLE integrationSecretsNext', definition, count=1, flags=re.I)
        definition = definition.replace("secret TEXT NOT NULL UNIQUE", "secret TEXT UNIQUE")
        opening = definition.index("(") + 1
        definition = definition[:opening] + "creatorUserId INTEGER NOT NULL REFERENCES users(id), creatorMigrationAssigned INTEGER NOT NULL DEFAULT 0 CHECK(creatorMigrationAssigned IN (0,1)), credentialAvailable INTEGER NOT NULL DEFAULT 1 CHECK(credentialAvailable IN (0,1)), " + definition[opening:]
        closing = definition.rfind(")")
        definition = definition[:closing] + ", FOREIGN KEY(creatorUserId, ledgerId) REFERENCES ledgerAccess(userId, ledgerId)" + definition[closing:]
        connection.execute(definition)
        columns = [row["name"] for row in connection.execute("PRAGMA table_info(integrationSecrets)")]
        columnSql = ", ".join(f'"{column}"' for column in columns)
        connection.execute(f"""INSERT INTO integrationSecretsNext ({columnSql}, creatorUserId, creatorMigrationAssigned)
            SELECT {columnSql}, (SELECT userId FROM ledgerAccess WHERE ledgerId = integrationSecrets.ledgerId AND role = 'owner'), 1 FROM integrationSecrets""")
        schemaObjects = connection.execute("SELECT sql FROM sqlite_master WHERE tbl_name = 'integrationSecrets' AND type IN ('index', 'trigger') AND sql IS NOT NULL").fetchall()
        allocatedSequence = connection.execute("SELECT seq FROM sqlite_sequence WHERE name = 'integrationSecrets'").fetchone()
        connection.execute("DROP TABLE integrationSecrets")
        connection.execute("ALTER TABLE integrationSecretsNext RENAME TO integrationSecrets")
        # Historical audit identities must not be reused after a table rebuild.
        if allocatedSequence:
            connection.execute("UPDATE sqlite_sequence SET seq = max(seq, ?) WHERE name = 'integrationSecrets'", (allocatedSequence[0],))
        for definition in schemaObjects:
            connection.execute(definition[0])
        connection.execute("""CREATE TRIGGER integrationCreatorImmutable BEFORE UPDATE OF creatorUserId ON integrationSecrets
            WHEN NEW.creatorUserId != OLD.creatorUserId BEGIN SELECT RAISE(ABORT, 'Integration creator is immutable'); END""")
        connection.execute("""CREATE TABLE sharingInvitations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ledgerId TEXT NOT NULL REFERENCES ledgers(id),
            recipientUserId INTEGER NOT NULL REFERENCES users(id),
            invitedBy INTEGER NOT NULL REFERENCES users(id),
            role TEXT NOT NULL CHECK(role IN ('member', 'auditor')),
            status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending','Accepted','Declined','Cancelled')),
            createdAt INTEGER NOT NULL, expiresAt INTEGER NOT NULL CHECK(expiresAt = createdAt + 604800))""")
        connection.execute("CREATE INDEX invitationRecipientIndex ON sharingInvitations(recipientUserId, status, expiresAt)")
        connection.execute("CREATE INDEX invitationLedgerIndex ON sharingInvitations(ledgerId, status)")
        connection.execute("CREATE TABLE invitationAttempts (ownerId INTEGER NOT NULL REFERENCES users(id), attemptedAt INTEGER NOT NULL)")
        connection.execute("CREATE INDEX invitationAttemptIndex ON invitationAttempts(ownerId, attemptedAt)")
        if connection.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Sharing migration foreign key verification failed")
        connection.execute("PRAGMA user_version = 27")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys = ON")
        installLedgerContext(connection)


class InvitationRateLimit(ValidationError):
    def __init__(self, retryAfter):
        self.retryAfter = retryAfter
        super().__init__(f"Invitation limit reached. Try again in {(retryAfter + 59) // 60} minutes.")


def accessibleLedgers(connection, userId):
    rows = [dict(row) for row in connection.execute("""SELECT l.id, l.name, a.role, owner.username AS ownerUsername
        FROM ledgerAccess a JOIN ledgers l ON l.id = a.ledgerId
        JOIN ledgerAccess oa ON oa.ledgerId = l.id AND oa.role = 'owner'
        JOIN users owner ON owner.id = oa.userId
        WHERE a.userId = ? AND a.enabled = 1""", (userId,))]
    rows.sort(key=lambda row: (row["name"].casefold(), row["ownerUsername"].casefold(), row["id"]))
    for row in rows:
        duplicate = sum(other["name"].casefold() == row["name"].casefold() for other in rows) > 1
        row["label"] = f"{row['name']} ({row['ownerUsername']})" if duplicate else row["name"]
    return rows


def recordSharingEvent(connection, ledgerId, action, recordType, recordId, before, after):
    connection.execute("""INSERT INTO auditEvents
        (ledgerId, changedAt, actorKind, actorId, actorLabel, action, recordType, recordId, beforeValues, afterValues, operationId)
        VALUES (?, strftime('%Y-%m-%dT%H:%M:%fZ','now'), auditActorKind(), auditActorId(), auditActorLabel(), ?, ?, ?, ?, ?, auditOperationId())""",
        (ledgerId, action, recordType, str(recordId), json.dumps(before) if before is not None else None, json.dumps(after) if after is not None else None))


def requireOwnerActor(connection):
    ledgerId = requireLedger(connection)
    if connection.actorKind != "user" or not connection.execute("""SELECT 1 FROM ledgerAccess a JOIN users u ON u.id = a.userId
        WHERE a.ledgerId = ? AND a.userId = ? AND a.role = 'owner' AND a.enabled = 1 AND u.enabled = 1""", (ledgerId, connection.actorId)).fetchone():
        raise ValidationError("Owner access required")
    return ledgerId


def createPersonalLedger(connection, userId, name):
    name = validateLedgerName(name)
    previousContext = (connection.ledgerId, connection.actorKind, connection.actorId, connection.actorLabel)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            user = connection.execute("SELECT username FROM users WHERE id = ? AND enabled = 1 AND passwordSetupRequired = 0", (userId,)).fetchone()
            if not user:
                raise ValidationError("Enabled login required")
            ledgerId = str(uuid4())
            connection.execute("INSERT INTO ledgers (id, name) VALUES (?, ?)", (ledgerId, name))
            bindLedger(connection, ledgerId, "user", userId, user["username"])
            connection.execute("INSERT INTO ledgerAccess (userId, ledgerId, role) VALUES (?, ?, 'owner')", (userId, ledgerId))
            recordSharingEvent(connection, ledgerId, "create", "ledgers", ledgerId, None, {"name": name, "owner": user["username"]})
            createExternalSystemAccount(connection)
            return ledgerId
    finally:
        connection.ledgerId, connection.actorKind, connection.actorId, connection.actorLabel = previousContext


def checkInvitationLimit(connection, now=None):
    requireOwnerActor(connection)
    now = int(time.time()) if now is None else now
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        timestamps = [row[0] for row in connection.execute("SELECT attemptedAt FROM invitationAttempts WHERE ownerId = ? AND attemptedAt > ? ORDER BY attemptedAt", (connection.actorId, now - 86400))]
        waits = []
        if len(timestamps) >= 20:
            waits.append(timestamps[-20] + 86400 - now)
        recent = [stamp for stamp in timestamps if stamp > now - 600]
        if len(recent) >= 5:
            waits.append(recent[-5] + 600 - now)
        if waits:
            raise InvitationRateLimit(max(waits))
        connection.execute("DELETE FROM invitationAttempts WHERE attemptedAt <= ?", (now - 86400,))
        connection.execute("INSERT INTO invitationAttempts VALUES (?, ?)", (connection.actorId, now))


def invitationSnapshot(connection, invitation):
    return {"ledger": connection.execute("SELECT name FROM ledgers WHERE id = ?", (invitation["ledgerId"],)).fetchone()[0],
            "username": connection.execute("SELECT username FROM users WHERE id = ?", (invitation["recipientUserId"],)).fetchone()[0],
            "inviter": connection.execute("SELECT username FROM users WHERE id = ?", (invitation["invitedBy"],)).fetchone()[0],
            "role": invitation["role"], "status": invitation["status"],
            "expiresAt": datetime.fromtimestamp(invitation["expiresAt"], timezone.utc).isoformat()}


def sendSharingInvitation(connection, username, role, now=None):
    ledgerId = requireOwnerActor(connection)
    now = int(time.time()) if now is None else now
    # Admission commits separately so invalid lookups consume quota as well.
    checkInvitationLimit(connection, now)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        requireOwnerActor(connection)
        if not isinstance(username, str) or not username.strip():
            raise ValidationError("Username is required")
        if role not in {"member", "auditor"}:
            raise ValidationError("Choose Member or Auditor")
        recipient = connection.execute("SELECT id, enabled FROM users WHERE usernameKey = ?", (username.strip().casefold(),)).fetchone()
        if not recipient:
            raise ValidationError("User not found")
        if not recipient["enabled"]:
            raise ValidationError("User is disabled")
        existingAccess = connection.execute("SELECT enabled FROM ledgerAccess WHERE ledgerId = ? AND userId = ?", (ledgerId, recipient["id"])).fetchone()
        if existingAccess and existingAccess["enabled"]:
            raise ValidationError("User already has access")
        if connection.execute("SELECT 1 FROM sharingInvitations WHERE ledgerId = ? AND recipientUserId = ? AND status = 'Pending' AND expiresAt > ?", (ledgerId, recipient["id"], now)).fetchone():
            raise ValidationError("Invitation already pending")
        invitationId = connection.execute("INSERT INTO sharingInvitations (ledgerId, recipientUserId, invitedBy, role, createdAt, expiresAt) VALUES (?, ?, ?, ?, ?, ?) RETURNING id", (ledgerId, recipient["id"], connection.actorId, role, now, now + 604800)).fetchone()["id"]
        invitation = connection.execute("SELECT * FROM sharingInvitations WHERE id = ?", (invitationId,)).fetchone()
        recordSharingEvent(connection, ledgerId, "invitation-sent", "sharingInvitations", invitationId, None, invitationSnapshot(connection, invitation))
        return invitationId


def recipientInvitations(connection, userId, now=None):
    now = int(time.time()) if now is None else now
    return [dict(row) for row in connection.execute("""SELECT i.id, i.ledgerId, l.name AS ledgerName, u.username AS inviter, i.role, i.expiresAt
        FROM sharingInvitations i JOIN ledgers l ON l.id = i.ledgerId JOIN users u ON u.id = i.invitedBy
        WHERE i.recipientUserId = ? AND i.status = 'Pending' AND i.expiresAt > ? ORDER BY i.createdAt, i.rowid""", (userId, now))]


def decideSharingInvitation(connection, invitationId, userId, decision, now=None):
    now = int(time.time()) if now is None else now
    if decision not in {"accept", "decline", "cancel"}:
        raise ValidationError("Invalid invitation decision")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        invitation = connection.execute("SELECT * FROM sharingInvitations WHERE id = ?", (invitationId,)).fetchone()
        # An invitation ID never grants access to another recipient's invitation.
        if not invitation or (decision != "cancel" and invitation["recipientUserId"] != userId) or (decision == "cancel" and invitation["ledgerId"] != connection.ledgerId):
            raise ValidationError("Invitation does not exist")
        if decision == "cancel":
            requireOwnerActor(connection)
        elif not connection.execute("SELECT 1 FROM users WHERE id = ? AND enabled = 1 AND passwordSetupRequired = 0", (userId,)).fetchone():
            raise ValidationError("Enabled login required")
        if invitation["status"] != "Pending" or invitation["expiresAt"] <= now:
            raise SubmissionConflict("Invitation is no longer pending or has expired")
        before = invitationSnapshot(connection, invitation)
        if decision == "accept":
            if not connection.execute("SELECT 1 FROM ledgerAccess WHERE ledgerId = ? AND role = 'owner'", (invitation["ledgerId"],)).fetchone():
                raise ValidationError("Ledger Owner is unavailable")
            membership = connection.execute("SELECT role, enabled FROM ledgerAccess WHERE ledgerId = ? AND userId = ?", (invitation["ledgerId"], userId)).fetchone()
            if membership and membership["enabled"]:
                raise SubmissionConflict("User already has access")
            connection.execute("""INSERT INTO ledgerAccess (userId, ledgerId, role, enabled) VALUES (?, ?, ?, 1)
                ON CONFLICT(userId, ledgerId) DO UPDATE SET role = excluded.role, enabled = 1""", (userId, invitation["ledgerId"], invitation["role"]))
            recordSharingEvent(connection, invitation["ledgerId"], "access-restored" if membership else "access-granted", "ledgerAccess", userId,
                               {"username": before["username"], "role": membership["role"], "accessEnabled": membership["enabled"]} if membership else None,
                               {"username": before["username"], "role": invitation["role"], "accessEnabled": True})
        status = {"accept": "Accepted", "decline": "Declined", "cancel": "Cancelled"}[decision]
        connection.execute("UPDATE sharingInvitations SET status = ? WHERE id = ?", (status, invitationId))
        recordSharingEvent(connection, invitation["ledgerId"], "invitation-" + status.lower(), "sharingInvitations", invitationId, before, {**before, "status": status})
        return invitation["ledgerId"]


def sharingAccessList(connection, includeOwnershipEligibility=False):
    ledgerId = requireLedger(connection)
    rows = [dict(row) for row in connection.execute("""SELECT u.id, u.username, a.role, a.enabled, u.enabled AS loginEnabled
        FROM ledgerAccess a JOIN users u ON u.id = a.userId WHERE a.ledgerId = ?
        ORDER BY a.role != 'owner', u.usernameKey, u.id""", (ledgerId,))]
    if includeOwnershipEligibility:
        requireOwnerActor(connection)
        for row in rows:
            row["ownershipTransferEligible"] = row["role"] == "member" and bool(row["enabled"]) and ownershipIdentity(connection, row["id"]) is not None
    return rows


def changeSharingAccess(connection, userId, role=None, revoke=False):
    ledgerId = requireOwnerActor(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        requireOwnerActor(connection)
        member = connection.execute("SELECT u.username, a.role, a.enabled FROM ledgerAccess a JOIN users u ON u.id = a.userId WHERE a.ledgerId = ? AND a.userId = ?", (ledgerId, userId)).fetchone()
        if not member or member["role"] == "owner":
            raise ValidationError("Choose an existing Member or Auditor")
        if not revoke and role not in {"member", "auditor"}:
            raise ValidationError("Choose Member or Auditor")
        before = {"username": member["username"], "role": member["role"], "accessEnabled": bool(member["enabled"])}
        after = {**before, "role": member["role"] if revoke else role, "accessEnabled": False if revoke else before["accessEnabled"]}
        if before == after:
            return
        connection.execute("UPDATE ledgerAccess SET role = ?, enabled = ? WHERE ledgerId = ? AND userId = ?", (after["role"], int(after["accessEnabled"]), ledgerId, userId))
        recordSharingEvent(connection, ledgerId, "access-revoked" if revoke else "role-changed", "ledgerAccess", userId, before, after)
        if not after["accessEnabled"] or after["role"] != "member":
            pending = pendingOwnershipTransfer(connection, ledgerId)
            if pending and pending["recipientUserId"] == userId:
                finishOwnershipOffer(connection, pending, "Cancelled")


ownershipOfferSelect = """SELECT t.*, l.name AS ledgerName, owner.username AS ownerUsername, recipient.username AS recipientUsername
    FROM ownershipTransfers t JOIN ledgers l ON l.id = t.ledgerId
    JOIN users owner ON owner.id = t.ownerUserId JOIN users recipient ON recipient.id = t.recipientUserId"""


def ownershipIdentity(connection, userId):
    from users import identityNeedsProfile
    user = connection.execute("SELECT * FROM users WHERE id = ?", (userId,)).fetchone()
    configuration = getattr(connection, "configuration", {"enforceEmailUsernames": False})
    if not user or not user["enabled"] or user["deleted"] or user["passwordSetupRequired"] or user["registrationExpired"]:
        return None
    if user["verificationStatus"] != "accepted" or identityNeedsProfile(user, configuration):
        return None
    return user


def currentLedgerOwner(connection, ledgerId):
    owner = connection.execute("""SELECT a.userId, u.username, l.name AS ledgerName
        FROM ledgerAccess a JOIN users u ON u.id = a.userId JOIN ledgers l ON l.id = a.ledgerId
        WHERE a.ledgerId = ? AND a.role = 'owner'""", (ledgerId,)).fetchone()
    if not owner:
        raise ValidationError("Ledger has no Owner")
    return owner


def eligibleOwnershipMember(connection, ledgerId, userId):
    if connection.execute("""SELECT 1 FROM ledgerAccess
        WHERE ledgerId = ? AND userId = ? AND enabled = 1 AND role = 'member'""", (ledgerId, userId)).fetchone():
        return ownershipIdentity(connection, userId)
    return None


def pendingOwnershipTransfer(connection, ledgerId):
    return connection.execute(ownershipOfferSelect + " WHERE t.ledgerId = ? AND t.status = 'Pending'", (ledgerId,)).fetchone()


def ownershipOfferDetails(offer):
    return {key: offer[key] for key in ("id", "ledgerId", "ledgerName", "ownerUsername", "recipientUsername", "expiresAt")}


def ownershipOfferSnapshot(offer, status):
    return {"ownerUsername": offer["ownerUsername"], "recipientUsername": offer["recipientUsername"], "status": status,
            "expiresAt": datetime.fromtimestamp(offer["expiresAt"], timezone.utc).isoformat()}


def finishOwnershipOffer(connection, offer, status):
    connection.execute("UPDATE ownershipTransfers SET status = ? WHERE id = ?", (status, offer["id"]))
    if status in {"Cancelled", "Declined"}:
        recordSharingEvent(connection, offer["ledgerId"], f"ownership-offer-{status.lower()}", "ownershipTransfers", offer["id"],
                           ownershipOfferSnapshot(offer, "Pending"), ownershipOfferSnapshot(offer, status))


def startOwnershipTransfer(connection, recipientUserId, currentPassword, expectedAuthVersion, now=None):
    from werkzeug.security import check_password_hash
    if not isinstance(currentPassword, str) or len(currentPassword) > 128:
        raise ValidationError("Current password is incorrect", code="incorrect_current_password")
    if not validSubmissionRecordId(connection, "users", recipientUserId):
        raise ValidationError("Choose an enabled Member of this ledger")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        ledgerId = requireOwnerActor(connection)
        owner = ownershipIdentity(connection, connection.actorId)
        if not owner or owner["authVersion"] != expectedAuthVersion:
            raise ValidationError("Your account changed. Sign in again.")
        if not check_password_hash(owner["passwordHash"], currentPassword):
            raise ValidationError("Current password is incorrect", code="incorrect_current_password")
        if not eligibleOwnershipMember(connection, ledgerId, recipientUserId):
            raise ValidationError("Choose an enabled Member of this ledger")
        now = int(time.time()) if now is None else now
        pending = pendingOwnershipTransfer(connection, ledgerId)
        if pending:
            if pending["expiresAt"] > now:
                raise SubmissionConflict("An ownership transfer is already pending")
            finishOwnershipOffer(connection, pending, "Expired")
        transferId = connection.execute("""INSERT INTO ownershipTransfers (ledgerId, ownerUserId, recipientUserId, createdAt, expiresAt)
            VALUES (?, ?, ?, ?, ?) RETURNING id""", (ledgerId, owner["id"], recipientUserId, now, now + 604800)).fetchone()["id"]
        offer = pendingOwnershipTransfer(connection, ledgerId)
        recordSharingEvent(connection, ledgerId, "ownership-offer-sent", "ownershipTransfers", transferId, None, ownershipOfferSnapshot(offer, "Pending"))
        return transferId


def sentOwnershipTransfer(connection, now=None):
    ledgerId = requireOwnerActor(connection)
    now = int(time.time()) if now is None else now
    offer = pendingOwnershipTransfer(connection, ledgerId)
    if offer and offer["ownerUserId"] == connection.actorId and offer["expiresAt"] > now:
        return ownershipOfferDetails(offer)
    return None


def receivedOwnershipTransfers(connection, userId, now=None):
    if connection.actorKind != "user" or connection.actorId != userId:
        raise ValidationError("Signed-in recipient required")
    now = int(time.time()) if now is None else now
    rows = connection.execute(ownershipOfferSelect + """ WHERE t.recipientUserId = ? AND t.status = 'Pending' AND t.expiresAt > ?
        AND EXISTS (SELECT 1 FROM ledgerAccess a WHERE a.ledgerId = t.ledgerId AND a.userId = t.ownerUserId AND a.role = 'owner')
        ORDER BY t.createdAt, t.rowid""", (userId, now)).fetchall()
    return [ownershipOfferDetails(offer) for offer in rows
            if ownershipIdentity(connection, offer["ownerUserId"]) and eligibleOwnershipMember(connection, offer["ledgerId"], userId)]


def decideOwnershipTransfer(connection, transferId, userId, decision, now=None, *, expectedAuthVersion=None):
    if decision not in {"accept", "decline", "cancel"}:
        raise ValidationError("Invalid ownership transfer decision")
    if connection.actorKind != "user" or connection.actorId != userId:
        raise ValidationError("Signed-in user required")
    previousContext = (connection.ledgerId, connection.actorKind, connection.actorId, connection.actorLabel)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            if expectedAuthVersion is not None:
                actor = ownershipIdentity(connection, userId)
                if not actor or actor["authVersion"] != expectedAuthVersion:
                    raise ValidationError("Your account changed. Sign in again.")
            offer = connection.execute(ownershipOfferSelect + " WHERE t.id = ?", (transferId,)).fetchone()
            if decision == "cancel":
                ledgerId = requireOwnerActor(connection)
                matching = offer and offer["ledgerId"] == ledgerId and offer["ownerUserId"] == userId
            else:
                matching = offer and offer["recipientUserId"] == userId
            if not matching:
                raise ValidationError("Ownership transfer does not exist")
            now = int(time.time()) if now is None else now
            if offer["status"] != "Pending" or offer["expiresAt"] <= now:
                raise SubmissionConflict("Ownership transfer is no longer pending or has expired")
            ledgerId = offer["ledgerId"]
            owner = currentLedgerOwner(connection, ledgerId)
            if owner["userId"] != offer["ownerUserId"]:
                raise SubmissionConflict("Ledger ownership has changed")
            if decision != "cancel":
                recipient = eligibleOwnershipMember(connection, ledgerId, userId)
                if not recipient or not ownershipIdentity(connection, owner["userId"]):
                    raise ValidationError("Ownership transfer accounts or access are no longer eligible")
                bindLedger(connection, ledgerId, "user", userId, recipient["username"])
            if decision == "accept":
                transferLedgerOwnership(connection, ledgerId, owner, recipient, True)
            finishOwnershipOffer(connection, offer, {"accept": "Accepted", "decline": "Declined", "cancel": "Cancelled"}[decision])
            return ledgerId
    finally:
        connection.ledgerId, connection.actorKind, connection.actorId, connection.actorLabel = previousContext


def transferLedgerOwnership(connection, ledgerId, owner, recipient, keepFormerMember):
    """Caller owns the write transaction and has validated both identities."""
    if not connection.in_transaction or connection.ledgerId != ledgerId:
        raise RuntimeError("Ownership transfer requires a bound write transaction")
    previousMembership = connection.execute("SELECT role, enabled FROM ledgerAccess WHERE ledgerId = ? AND userId = ?",
                                           (ledgerId, recipient["id"])).fetchone()
    guard = connection.execute("SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'preserveOwnerAccess'").fetchone()
    if not guard:
        raise RuntimeError("Ownership protection is missing")
    # SQLite DDL rolls back with the role updates. The write lock prevents
    # any other connection from writing before the original trigger is restored.
    connection.execute("DROP TRIGGER preserveOwnerAccess")
    demoted = connection.execute("UPDATE ledgerAccess SET role = 'member', enabled = ? WHERE ledgerId = ? AND userId = ? AND role = 'owner'",
                                 (int(keepFormerMember), ledgerId, owner["userId"]))
    if demoted.rowcount != 1:
        raise SubmissionConflict("Ledger ownership has changed")
    connection.execute("""INSERT INTO ledgerAccess (userId, ledgerId, role, enabled) VALUES (?, ?, 'owner', 1)
        ON CONFLICT(userId, ledgerId) DO UPDATE SET role = excluded.role, enabled = excluded.enabled""", (recipient["id"], ledgerId))
    connection.execute(guard["sql"])
    names = {"ownerUsername": owner["username"], "recipientUsername": recipient["username"]}
    before = {**names, "outgoingRole": "owner", "outgoingAccess": "Enabled",
              "incomingRole": previousMembership["role"] if previousMembership else "None",
              "incomingAccess": "Enabled" if previousMembership and previousMembership["enabled"] else "Disabled"}
    after = {**names, "outgoingRole": "member", "outgoingAccess": "Enabled" if keepFormerMember else "Disabled",
             "incomingRole": "owner", "incomingAccess": "Enabled"}
    recordSharingEvent(connection, ledgerId, "ownership-transferred", "ownershipTransfers", ledgerId, before, after)


def ownershipRecoveryDetails(connection, ledgerId, recipientUserId):
    if connection.actorKind != "system":
        raise ValidationError("Ownership recovery requires server access")
    owner = currentLedgerOwner(connection, ledgerId)
    if not validSubmissionRecordId(connection, "users", recipientUserId) or recipientUserId == owner["userId"]:
        raise ValidationError("Choose a different user for the new Owner")
    recipient = ownershipIdentity(connection, recipientUserId)
    if not recipient:
        raise ValidationError("The new Owner must have an enabled account that can sign in")
    return {"ledgerId": ledgerId, "ledgerName": owner["ledgerName"], "ownerId": owner["userId"], "ownerUsername": owner["username"],
            "recipientId": recipient["id"], "recipientUsername": recipient["username"]}


def recoverLedgerOwnership(connection, ledgerId, expectedOwnerId, recipientUserId, keepFormerMember=True):
    if type(keepFormerMember) is not bool:
        raise ValidationError("Choose whether the former Owner keeps Member access")
    previousContext = (connection.ledgerId, connection.actorKind, connection.actorId, connection.actorLabel)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            details = ownershipRecoveryDetails(connection, ledgerId, recipientUserId)
            if details["ownerId"] != expectedOwnerId:
                raise SubmissionConflict("Ledger ownership has changed. Review the recovery again.")
            bindLedger(connection, ledgerId, "system", "cli", "Command line")
            owner = currentLedgerOwner(connection, ledgerId)
            recipient = ownershipIdentity(connection, recipientUserId)
            pending = pendingOwnershipTransfer(connection, ledgerId)
            if pending:
                finishOwnershipOffer(connection, pending, "Cancelled")
            transferLedgerOwnership(connection, ledgerId, owner, recipient, keepFormerMember)
            return ledgerId
    finally:
        connection.ledgerId, connection.actorKind, connection.actorId, connection.actorLabel = previousContext


def migrateToVersion28(connection):
    """Account identity/challenge state is separate from every financial ledger."""
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        for definition in (
            "firstName TEXT NOT NULL DEFAULT ''",
            "lastName TEXT NOT NULL DEFAULT ''",
            "verificationStatus TEXT NOT NULL DEFAULT 'accepted' CHECK(verificationStatus IN ('accepted','pending'))",
            "acceptanceMethod TEXT NOT NULL DEFAULT 'existing'",
            "registrationCreatedAt INTEGER",
            "registrationExpiresAt INTEGER",
            "registrationExpired INTEGER NOT NULL DEFAULT 0 CHECK(registrationExpired IN (0,1))",
        ):
            connection.execute("ALTER TABLE users ADD COLUMN " + definition)
        connection.execute("""CREATE TABLE userEvents (
            id INTEGER PRIMARY KEY AUTOINCREMENT, userId INTEGER NOT NULL REFERENCES users(id),
            changedAt TEXT NOT NULL, actorKind TEXT NOT NULL, actorId TEXT NOT NULL,
            actorLabel TEXT NOT NULL, action TEXT NOT NULL, beforeValues TEXT, afterValues TEXT)""")
        for action in ("UPDATE", "DELETE"):
            connection.execute(f"CREATE TRIGGER userEventsNo{action} BEFORE {action} ON userEvents BEGIN SELECT RAISE(ABORT, 'User events are append-only'); END")
        connection.execute("""CREATE TABLE verificationChallenges (
            userId INTEGER PRIMARY KEY REFERENCES users(id), purpose TEXT NOT NULL CHECK(purpose IN ('registration','migration')),
            address TEXT NOT NULL, verifier TEXT NOT NULL, issuedAt INTEGER NOT NULL,
            expiresAt INTEGER NOT NULL, consumedAt INTEGER, firstName TEXT NOT NULL, lastName TEXT NOT NULL)""")
        connection.execute("""CREATE TABLE verificationState (
            userId INTEGER PRIMARY KEY REFERENCES users(id), failedAttempts INTEGER NOT NULL DEFAULT 0,
            cooldownUntil INTEGER NOT NULL DEFAULT 0)""")
        connection.execute("CREATE TABLE verificationSendAttempts (userId INTEGER NOT NULL REFERENCES users(id), address TEXT NOT NULL, attemptedAt INTEGER NOT NULL)")
        connection.execute("CREATE INDEX verificationSendUserTime ON verificationSendAttempts(userId, attemptedAt)")
        connection.execute("CREATE INDEX verificationSendAddressTime ON verificationSendAttempts(address, attemptedAt)")
        connection.execute("CREATE TABLE registrationAttempts (address TEXT NOT NULL, attemptedAt INTEGER NOT NULL)")
        connection.execute("CREATE INDEX registrationAddressTime ON registrationAttempts(address, attemptedAt)")
        connection.execute("PRAGMA user_version = 28")


def migrateToVersion31(connection):
    """Apply all 26.11 schema changes as one atomic upgrade from version 30."""
    from push import migrateNotificationDevices
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        migrateNotificationDevices(connection)
        migratePasswordRecovery(connection)
        migrateBrowserSessions(connection)
        connection.execute("PRAGMA user_version = 31")


def migratePasswordRecovery(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS recoveryEligibility (
        userId INTEGER PRIMARY KEY REFERENCES users(id), address TEXT NOT NULL,
        method TEXT NOT NULL CHECK(method IN ('email-code', 'cli-trust')))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS passwordRecoveryLinks (
        userId INTEGER PRIMARY KEY REFERENCES users(id), tokenDigest TEXT NOT NULL UNIQUE,
        address TEXT NOT NULL, authVersion INTEGER NOT NULL, issuedAt INTEGER NOT NULL,
        expiresAt INTEGER NOT NULL, consumedAt INTEGER)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS passwordRecoveryAttempts (
        accountKey TEXT NOT NULL, clientAddress TEXT NOT NULL, attemptedAt INTEGER NOT NULL)""")
    connection.execute("CREATE INDEX IF NOT EXISTS passwordRecoveryAccountAttempts ON passwordRecoveryAttempts(accountKey, attemptedAt)")
    connection.execute("CREATE INDEX IF NOT EXISTS passwordRecoveryIpAttempts ON passwordRecoveryAttempts(clientAddress, attemptedAt)")
    # Only a consumed challenge for this exact current address proves historical
    # mailbox verification. Manual acceptance and email-like text do not.
    from users import emailLikeUsername
    for user in connection.execute("""SELECT u.id, u.username FROM users u JOIN verificationChallenges v ON v.userId = u.id
        WHERE u.acceptanceMethod = 'email-code' AND v.consumedAt IS NOT NULL AND v.address = u.username""").fetchall():
        if emailLikeUsername(user["username"]):
            connection.execute("INSERT OR IGNORE INTO recoveryEligibility VALUES (?, ?, 'email-code')", (user["id"], user["username"]))


def createDeviceLabelTable(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS deviceLabels (
        userId INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        installationId TEXT NOT NULL CHECK(length(installationId) > 0),
        label TEXT NOT NULL CHECK(length(label) <= 60),
        PRIMARY KEY(userId, installationId))""")


def validateDeviceLabel(label):
    if not isinstance(label, str):
        raise ValidationError("Device label must be text")
    label = label.strip()
    if len(label) > 60 or any(unicodedata.category(character) in {"Cc", "Cf", "Cs"} for character in label):
        raise ValidationError("Device label allows up to 60 characters without control characters")
    return label


def saveDeviceLabel(connection, userId, installationId, label):
    # A saved blank label is an explicit choice to use the browser name.
    connection.execute("""INSERT INTO deviceLabels (userId, installationId, label) VALUES (?, ?, ?)
        ON CONFLICT(userId, installationId) DO UPDATE SET label = excluded.label""", (userId, installationId, label))


def promoteNotificationDeviceLabel(connection, userId, installationId, label):
    try:
        label = validateDeviceLabel(label)
    except ValidationError:
        return
    if label:
        connection.execute("INSERT OR IGNORE INTO deviceLabels (userId, installationId, label) VALUES (?, ?, ?)",
                           (userId, installationId, label))


def migrateDeviceLabels(connection):
    createDeviceLabelTable(connection)
    # Keep the first nonblank label in enrollment order, matching the
    # existing selection rule when the same installation spans ledgers.
    linked = connection.execute("""SELECT id, userId, installationId, subscription
        FROM pushSubscriptions WHERE installationId != '' ORDER BY rowid""").fetchall()
    for row in linked:
        try:
            subscription = json.loads(row["subscription"])
        except (TypeError, ValueError):
            continue
        if isinstance(subscription, dict) and "deviceLabel" in subscription:
            promoteNotificationDeviceLabel(connection, row["userId"], row["installationId"], subscription.pop("deviceLabel"))
            connection.execute("UPDATE pushSubscriptions SET subscription = ? WHERE id = ?",
                               (json.dumps(subscription), row["id"]))


def createOwnershipTransferTable(connection):
    connection.execute("""CREATE TABLE ownershipTransfers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ledgerId TEXT NOT NULL REFERENCES ledgers(id) ON DELETE CASCADE,
        ownerUserId INTEGER NOT NULL REFERENCES users(id),
        recipientUserId INTEGER NOT NULL REFERENCES users(id) CHECK (recipientUserId != ownerUserId),
        createdAt INTEGER NOT NULL,
        expiresAt INTEGER NOT NULL CHECK (expiresAt = createdAt + 604800),
        status TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending', 'Accepted', 'Declined', 'Cancelled', 'Expired'))
    )""")
    connection.execute("CREATE UNIQUE INDEX pendingOwnershipTransferPerLedger ON ownershipTransfers(ledgerId) WHERE status = 'Pending'")
    connection.execute("CREATE INDEX ownershipTransferRecipient ON ownershipTransfers(recipientUserId, status)")


def createSavingsGoalsTable(connection):
    accountType = "TEXT" if recordUsesUuids(connection, "accounts") else "INTEGER"
    connection.execute(f"""CREATE TABLE savingsGoals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ledgerId TEXT NOT NULL DEFAULT (currentLedgerId()) REFERENCES ledgers(id),
        accountId {accountType} NOT NULL,
        name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 100),
        fixedTargetCents INTEGER CHECK (fixedTargetCents > 0),
        budgetMonths INTEGER CHECK (budgetMonths > 0),
        ignoreExpectedIncome INTEGER NOT NULL DEFAULT 0 CHECK (ignoreExpectedIncome IN (0, 1)),
        roundingCents INTEGER CHECK (roundingCents > 0),
        targetDate TEXT,
        savedCents INTEGER NOT NULL CHECK (savedCents >= 0),
        revision INTEGER NOT NULL DEFAULT 1,
        CHECK ((fixedTargetCents IS NULL) != (budgetMonths IS NULL)),
        CHECK (budgetMonths IS NOT NULL OR (ignoreExpectedIncome = 0 AND roundingCents IS NULL)),
        FOREIGN KEY (ledgerId, accountId) REFERENCES accounts(ledgerId, id)
    )""")
    connection.execute("CREATE INDEX savingsGoalsAccountIndex ON savingsGoals(ledgerId, accountId)")
    connection.execute("CREATE UNIQUE INDEX savingsGoalsLedgerId ON savingsGoals(ledgerId, id)")
    for action, prefix in (("INSERT", "NEW"), ("UPDATE", "OLD"), ("DELETE", "OLD")):
        connection.execute(f"""CREATE TRIGGER savingsGoalsWriteScope{action} BEFORE {action} ON savingsGoals
            WHEN {prefix}.ledgerId != currentLedgerId() BEGIN SELECT RAISE(ABORT, 'Record does not exist'); END""")
    connection.execute("""CREATE TRIGGER savingsGoalsLedgerImmutable BEFORE UPDATE OF ledgerId ON savingsGoals
        WHEN NEW.ledgerId != OLD.ledgerId BEGIN SELECT RAISE(ABORT, 'Ledger assignment is immutable'); END""")
    connection.execute("""CREATE TRIGGER savingsGoalsAccountActive BEFORE UPDATE OF active, accountClass ON accounts
        WHEN (NEW.active != 1 OR NEW.accountClass != 'cash') AND EXISTS (
            SELECT 1 FROM savingsGoals WHERE ledgerId = OLD.ledgerId AND accountId = OLD.id)
        BEGIN SELECT RAISE(ABORT, 'Move or delete this account’s savings goals first.'); END""")

def addSavingsGoalBudgetSelection(connection):
    connection.execute("""ALTER TABLE savingsGoals ADD COLUMN selectedBudgetItems TEXT CHECK (
        selectedBudgetItems IS NULL OR (budgetMonths IS NOT NULL AND ignoreExpectedIncome = 0
        AND json_valid(selectedBudgetItems) AND json_type(selectedBudgetItems) = 'object')
    )""")
    for action in ("INSERT", "UPDATE", "DELETE"):
        connection.execute(f"DROP TRIGGER IF EXISTS auditsavingsGoals{action}")
    installTableAuditTriggers(connection, ("savingsGoals",))
    # The Budget tables can reuse deleted row IDs. Detach the selected identity
    # in the same transaction while retaining its name for review.
    for table, kind, nameSql in (
        ("sinkingFundPlans", "plan", "(SELECT name FROM transactionTemplates WHERE ledgerId = OLD.ledgerId AND id = OLD.templateId)"),
        ("flexibleCategoryBudgets", "flexible", "(SELECT name FROM categories WHERE ledgerId = OLD.ledgerId AND id = OLD.categoryId)"),
        ("plannedCreditPayments", "payment", "OLD.description"),
        ("expectedIncomePlans", "income", "(SELECT name FROM transactionTemplates WHERE ledgerId = OLD.ledgerId AND id = OLD.templateId)"),
    ):
        itemPath = f"""'$."{kind}:' || OLD.id || '"'"""
        removedPath = f"""'$."removed:{kind}:' || OLD.id || '"'"""
        connection.execute(f"""CREATE TRIGGER savingsGoalBudgetDeleted{table} AFTER DELETE ON {table}
            BEGIN
                UPDATE savingsGoals SET selectedBudgetItems = json_remove(json_set(selectedBudgetItems, {removedPath},
                    COALESCE({nameSql}, json_extract(selectedBudgetItems, {itemPath}))), {itemPath}),
                    revision = revision + 1
                WHERE ledgerId = OLD.ledgerId AND json_type(selectedBudgetItems, {itemPath}) = 'text';
            END""")


def hasTemplateDisplayOrder(connection):
    return any(row["name"] == "displayOrder" for row in connection.execute("PRAGMA table_info(transactionTemplates)"))


def hasSavingsGoalBudgetSelection(connection):
    return any(row["name"] == "selectedBudgetItems" for row in connection.execute("PRAGMA table_info(savingsGoals)"))


def version32SchemaNeedsCompletion(connection):
    return (
        not all(hasTable(connection, table) for table in ("dailyBackupState", "deviceLabels", "ownershipTransfers"))
        or not hasSavingsGoalBudgetSelection(connection)
        or hasTemplateDisplayOrder(connection)
    )


def migrateToVersion32(connection, *, recordVersion=True):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        createDailyBackupState(connection)
        if not hasTable(connection, "deviceLabels"):
            migrateDeviceLabels(connection)
        if not hasTable(connection, "ownershipTransfers"):
            createOwnershipTransferTable(connection)
        if not hasTable(connection, "savingsGoals"):
            createSavingsGoalsTable(connection)
        if not hasSavingsGoalBudgetSelection(connection):
            addSavingsGoalBudgetSelection(connection)
        if hasTemplateDisplayOrder(connection):
            # Audit triggers reference the old column. Rebuild them without changing past events.
            for action in ("INSERT", "UPDATE", "DELETE"):
                connection.execute(f"DROP TRIGGER audittransactionTemplates{action}")
            connection.execute("ALTER TABLE transactionTemplates DROP COLUMN displayOrder")
            installTableAuditTriggers(connection, ("transactionTemplates",))
        if recordVersion:
            connection.execute("PRAGMA user_version = 32")


def version33SchemaNeedsCompletion(connection):
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(savingsGoals)")}
    pending = connection.execute("SELECT sql FROM sqlite_schema WHERE name = 'pendingSubmissions'").fetchone()
    return not {"autoIncoming", "coverShortfalls"} <= columns or not pending or "'goal'" not in pending[0]


def migrateToVersion33(connection):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(savingsGoals)")}
        for field in ("autoIncoming", "coverShortfalls"):
            if field not in columns:
                connection.execute(f"ALTER TABLE savingsGoals ADD COLUMN {field} INTEGER NOT NULL DEFAULT 0 CHECK ({field} IN (0, 1))")
            connection.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS savingsGoals_{field} ON savingsGoals(ledgerId, accountId) WHERE {field} = 1")
        for action in ("INSERT", "UPDATE", "DELETE"):
            connection.execute(f"DROP TRIGGER IF EXISTS auditsavingsGoals{action}")
        installTableAuditTriggers(connection, ("savingsGoals",))

        definition = connection.execute("SELECT sql FROM sqlite_schema WHERE name = 'pendingSubmissions'").fetchone()[0]
        if "'goal'" not in definition:
            sequence = connection.execute("SELECT rowid, seq FROM sqlite_sequence WHERE name = 'pendingSubmissions'").fetchone()
            objects = connection.execute("SELECT sql FROM sqlite_schema WHERE tbl_name = 'pendingSubmissions' AND type IN ('index', 'trigger') AND sql IS NOT NULL ORDER BY type, name").fetchall()
            definition = definition[definition.index("("):].replace("kind IN ('transaction', 'transfer')", "kind IN ('transaction', 'transfer', 'goal')").replace(
                "(kind = 'transfer' AND originalRole IS NULL AND transactionId IS NULL)",
                "(kind = 'transfer' AND originalRole IS NULL AND transactionId IS NULL) OR "
                "(kind = 'goal' AND source = 'integration' AND originalRole IS NULL AND transactionId IS NULL AND transferId IS NULL AND pinned = 0)",
            )
            connection.execute("DROP VIEW IF EXISTS temp.scopedpendingSubmissions")
            connection.execute("CREATE TABLE pendingSubmissionsNext " + definition)
            connection.execute("INSERT INTO pendingSubmissionsNext SELECT * FROM pendingSubmissions")
            connection.execute("DROP TABLE pendingSubmissions")
            connection.execute("ALTER TABLE pendingSubmissionsNext RENAME TO pendingSubmissions")
            connection.execute("DELETE FROM sqlite_sequence WHERE name = 'pendingSubmissions'")
            if sequence:
                connection.execute("INSERT INTO sqlite_sequence(rowid, name, seq) VALUES (?, 'pendingSubmissions', ?)", (sequence["rowid"], sequence["seq"]))
            for row in objects:
                connection.execute(row[0])
        installBrowserRecordIds(connection)
        connection.execute("PRAGMA user_version = 33")


uuidReferenceColumns = {
    "accountId": "accounts", "fromAccountId": "accounts", "toAccountId": "accounts",
    "categoryId": "categories", "parentCategoryId": "categories", "reimbursementCategoryId": "categories",
    "goalId": "savingsGoals", "transactionId": "transactions", "executedTransactionId": "transactions",
    "templateId": "transactionTemplates", "linkedTemplateId": "transactionTemplates",
    "planId": "simulatorPlans", "duplicatePlanId": "simulatorPlans", "rowId": "simulatorRows",
    "proposalId": "pendingSubmissions", "lastProposalId": "pendingSubmissions",
    "integrationId": "integrationSecrets", "secretId": "integrationSecrets",
    "userId": "users", "creatorUserId": "users", "recipientUserId": "users",
    "ownerUserId": "users", "invitedBy": "users", "ownerId": "users",
    "recipientId": "users", "formerOwnerId": "users", "newOwnerId": "users",
    "invitationId": "sharingInvitations", "lastInvitationId": "sharingInvitations",
}

budgetKeyTables = {"plan": "sinkingFundPlans", "flexible": "flexibleCategoryBudgets",
                   "payment": "plannedCreditPayments", "income": "expectedIncomePlans"}
actorKeyTables = {"user": "users", "integration": "integrationSecrets"}
singletonKeys = {
    "dailyBackupState": "cb31d22f-cb1c-4f06-8f78-4206e5d30ecd",
    "pushConfiguration": "4307ef83-2478-422f-9fc2-4cdcb37b1212",
}

uuidPrimaryKey = f"""id TEXT PRIMARY KEY NOT NULL DEFAULT ({randomUuidSql})
    CHECK(length(id) = 36 AND length(replace(id, '-', '')) = 32
        AND substr(id, 9, 1) = '-' AND substr(id, 14, 1) = '-'
        AND substr(id, 19, 1) = '-' AND substr(id, 24, 1) = '-'
        AND substr(id, 15, 1) = '4' AND substr(id, 20, 1) GLOB '[89ab]'
        AND replace(id, '-', '') NOT GLOB '*[^0-9a-f]*')"""


def migrateUuidKeys(connection):
    """Promote the remaining record identities and their references within schema 33."""
    for table in (*ledgerTables, "savingsGoals", "users"):
        connection.execute(f"DROP VIEW IF EXISTS temp.scoped{table}")
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            tables = {row["name"]: row["sql"] for row in connection.execute("""SELECT name, sql FROM sqlite_schema
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'""")}
            columnsByTable = {
                table: {row["name"]: row for row in connection.execute("SELECT * FROM pragma_table_info(?)", (table,))}
                for table in tables
            }
            promoted = {table for table in uuidKeyTables & tables.keys() if columnsByTable[table]["id"]["type"] != "TEXT"}
            if not promoted:
                return
            aliases, retired = {}, {}

            def identity(table, ledgerId, value):
                # Notifications store the last invitation across ledger enrollments.
                scopedLedger = ledgerId if table != "sharingInvitations" and "ledgerId" in columnsByTable.get(table, {}) else None
                return table, scopedLedger, value

            for row in connection.execute("SELECT * FROM browserRecordIds ORDER BY rowid"):
                if row["recordType"] in promoted:
                    registry = aliases if row["active"] else retired
                    registry[identity(row["recordType"], row["ledgerId"], row["recordId"])] = row["publicId"]
            for table in sorted(promoted):
                ledgerColumn = "ledgerId" if "ledgerId" in columnsByTable[table] else "NULL"
                for row in connection.execute(f'SELECT id, {ledgerColumn} AS scope FROM "{table}"'):
                    key = identity(table, row["scope"], row["id"])
                    if key not in aliases:
                        aliases[key] = singletonKeys.get(table) or str(uuid4())
            missing = {}

            def historicalId(table, ledgerId, value, *, retiredFirst=False):
                if table not in promoted:
                    return value
                if type(value) is str and value.isascii() and value.isdecimal() and len(value) <= 19:
                    value = int(value)
                if type(value) is not int:
                    return value
                key = identity(table, ledgerId, value)
                # A missing or reused legacy identity must never bind a draft to a replacement.
                if retiredFirst and key in retired:
                    return retired[key]
                if key not in aliases and key not in retired and key not in missing:
                    missing[key] = str(uuid4())
                return aliases.get(key) or retired.get(key) or missing[key]

            def convertBudgetKey(key, ledgerId):
                parts = key.removeprefix("removed:").split(":", 1)
                if len(parts) != 2 or parts[0] not in budgetKeyTables:
                    return key
                removed = key.startswith("removed:")
                identifier = historicalId(budgetKeyTables[parts[0]], ledgerId, parts[1], retiredFirst=removed)
                return f"{'removed:' if removed else ''}{parts[0]}:{identifier}"

            def migrateJson(raw, ledgerId, recordType=None, *, pending=False):
                if raw is None:
                    return None
                try:
                    original = json.loads(raw)
                except (TypeError, ValueError):
                    return raw

                def rewrite(value, recordType=None):
                    if isinstance(value, list):
                        return [rewrite(item, recordType) for item in value]
                    if not isinstance(value, dict):
                        return value
                    result = {}
                    for field, entry in value.items():
                        target = recordType if field == "id" else uuidReferenceColumns.get(field)
                        if field == "actorId":
                            target = actorKeyTables.get(value.get("actorKind"))
                        if target in promoted:
                            result[field] = historicalId(target, ledgerId, entry, retiredFirst=pending)
                        elif field == "value" and recordType == "applicationSettings" and value.get("key") == "reimbursementCategoryId":
                            result[field] = historicalId("categories", ledgerId, entry)
                        elif field == "selectedBudgetItems" and isinstance(entry, dict):
                            result[field] = {convertBudgetKey(key, ledgerId): name for key, name in entry.items()}
                        elif field in {"originalContent", "reviewContent", "sourceSnapshot", "movedSnapshot"} and isinstance(entry, str):
                            nestedType = "transactions" if field in {"sourceSnapshot", "movedSnapshot"} else None
                            result[field] = migrateJson(entry, ledgerId, nestedType, pending=pending)
                        else:
                            result[field] = rewrite(entry)
                    return result

                if recordType == "budgetSelection" and isinstance(original, dict):
                    updated = {convertBudgetKey(key, ledgerId): name for key, name in original.items()}
                else:
                    updated = rewrite(original, recordType)
                return json.dumps(updated, ensure_ascii=False, separators=(",", ":"), sort_keys=True) if updated != original else raw

            triggers = connection.execute("SELECT name, sql FROM sqlite_schema WHERE type = 'trigger' ORDER BY rowid").fetchall()
            for trigger in triggers:
                connection.execute(f'DROP TRIGGER "{trigger["name"]}"')

            sequences = {row["name"]: row for row in connection.execute("SELECT rowid, name, seq FROM sqlite_sequence")} if hasTable(connection, "sqlite_sequence") else {}
            for table, definition in tables.items():
                columns = columnsByTable[table]
                references = {field: target for field, target in uuidReferenceColumns.items() if field in columns}
                references.update({row["from"]: row["table"] for row in connection.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,))
                                   if row["to"] == "id" and row["table"] in uuidKeyTables})
                if table in promoted:
                    references["id"] = table
                references = {field: target for field, target in references.items()
                              if target in promoted and columns[field]["type"] == "INTEGER"}
                if not references:
                    continue
                indexes = connection.execute("SELECT sql FROM sqlite_schema WHERE tbl_name = ? AND type = 'index' AND sql IS NOT NULL ORDER BY rowid", (table,)).fetchall()
                sequence = sequences.get(table)
                nextTable = f"{table}UuidMigration"
                definition = definition[definition.index("("):]
                for field in references:
                    if field == "id":
                        pattern = r"\bid\s+INTEGER\s+PRIMARY KEY(?:\s+AUTOINCREMENT)?\b"
                        replacement = uuidPrimaryKey
                        if table in singletonKeys:
                            fixed = singletonKeys[table]
                            replacement = f"id TEXT PRIMARY KEY NOT NULL DEFAULT ('{fixed}')"
                            definition = re.sub(r"\bid INTEGER PRIMARY KEY DEFAULT 1\b", "id INTEGER PRIMARY KEY", definition)
                            definition = definition.replace("CHECK(id = 1)", f"CHECK(id = '{fixed}')")
                    elif table == "pushSubscriptions" and field == "lastProposalId":
                        pattern = r"\blastProposalId\s+INTEGER\s+NOT NULL\b"
                        replacement = "lastProposalId TEXT"
                    else:
                        pattern = rf"\b{field}\s+INTEGER\b"
                        replacement = f"{field} TEXT"
                        if columns[field]["pk"] and sum(bool(column["pk"]) for column in columns.values()) == 1:
                            replacement += " NOT NULL"
                    definition, changed = re.subn(pattern, replacement, definition, count=1, flags=re.I)
                    if changed != 1:
                        raise RuntimeError(f"Unable to migrate the {table}.{field} UUID reference")
                connection.execute(f'CREATE TABLE "{nextTable}" {definition}')
                columnList = ", ".join(f'"{column}"' for column in columns)
                placeholders = ", ".join("?" for _ in columns)
                preserveRowOrder = table in promoted
                if preserveRowOrder:
                    columnList = f"rowid, {columnList}"
                    placeholders = f"?, {placeholders}"

                def translated(row):
                    ledgerId = row["ledgerId"] if "ledgerId" in columns else None
                    values = {column: row[column] for column in columns}
                    for column, target in references.items():
                        value = row[column]
                        if column == "lastProposalId":
                            values[column] = historicalId(target, ledgerId, value) if value else None
                        elif value is not None:
                            values[column] = aliases[identity(target, ledgerId, value)]
                    return (row["oldRowOrder"], *values.values()) if preserveRowOrder else tuple(values.values())

                connection.executemany(f'INSERT INTO "{nextTable}" ({columnList}) VALUES ({placeholders})',
                                       (translated(row) for row in connection.execute(f'SELECT rowid AS oldRowOrder, * FROM "{table}" ORDER BY rowid')))
                connection.execute(f'DROP TABLE "{table}"')
                connection.execute(f'ALTER TABLE "{nextTable}" RENAME TO "{table}"')
                if sequence is not None and "id" not in references:
                    connection.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
                    connection.execute("INSERT INTO sqlite_sequence(rowid, name, seq) VALUES (?, ?, ?)",
                                       (sequence["rowid"], table, sequence["seq"]))
                for index in indexes:
                    connection.execute(index["sql"])

            if "categories" in promoted:
                for row in connection.execute("SELECT ledgerId, value FROM applicationSettings WHERE key = 'reimbursementCategoryId'").fetchall():
                    connection.execute("UPDATE applicationSettings SET value = ? WHERE ledgerId = ? AND key = 'reimbursementCategoryId'",
                                       (historicalId("categories", row["ledgerId"], row["value"]), row["ledgerId"]))

            for row in connection.execute("SELECT id, ledgerId, selectedBudgetItems FROM savingsGoals WHERE selectedBudgetItems IS NOT NULL").fetchall():
                selection = migrateJson(row["selectedBudgetItems"], row["ledgerId"], "budgetSelection")
                if selection != row["selectedBudgetItems"]:
                    connection.execute("UPDATE savingsGoals SET selectedBudgetItems = ? WHERE id = ?", (selection, row["id"]))

            for row in connection.execute("SELECT id, ledgerId, status, originalContent, reviewContent, sourceSnapshot FROM pendingSubmissions").fetchall():
                fields = ("originalContent", "reviewContent", "sourceSnapshot")
                migrated = [migrateJson(row[field], row["ledgerId"], "transactions" if field == "sourceSnapshot" else None,
                                        pending=row["status"] == "Pending") for field in fields]
                if migrated != [row[field] for field in fields]:
                    connection.execute("UPDATE pendingSubmissions SET originalContent=?, reviewContent=?, sourceSnapshot=? WHERE id=?",
                                       (*migrated, row["id"]))

            for table, recordType in (("auditEvents", None), ("userEvents", "users")):
                for row in connection.execute(f"SELECT * FROM {table}").fetchall():
                    ledgerId = row["ledgerId"] if table == "auditEvents" else None
                    actorId = historicalId(actorKeyTables.get(row["actorKind"]), ledgerId, row["actorId"])
                    kind = recordType or row["recordType"]
                    before = migrateJson(row["beforeValues"], ledgerId, kind)
                    after = migrateJson(row["afterValues"], ledgerId, kind)
                    connection.execute(f"UPDATE {table} SET actorId=?, beforeValues=?, afterValues=? WHERE id=?",
                                       (actorId, before, after, row["id"]))
                    if table == "auditEvents":
                        key = historicalId(kind, ledgerId, row["recordId"])
                        connection.execute("UPDATE auditEvents SET recordId = ? WHERE id = ?", (key, row["id"]))

            for row in connection.execute("SELECT id, ledgerId, subscription FROM pushSubscriptions").fetchall():
                subscription = migrateJson(row["subscription"], row["ledgerId"])
                if subscription != row["subscription"]:
                    connection.execute("UPDATE pushSubscriptions SET subscription = ? WHERE id = ?", (subscription, row["id"]))

            for trigger in triggers:
                if not trigger["name"].startswith("browserId"):
                    connection.execute(trigger["sql"])
            if connection.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("UUID migration failed the foreign key check")
    finally:
        connection.execute("PRAGMA foreign_keys = ON")


def migrateBrowserSessions(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS browserSessions (
        tokenDigest TEXT PRIMARY KEY CHECK(length(tokenDigest) = 64),
        userId INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        authVersion INTEGER NOT NULL, expiresAt REAL NOT NULL, snapshot TEXT NOT NULL)""")
    connection.execute("CREATE INDEX IF NOT EXISTS browserSessionsUser ON browserSessions(userId)")
    connection.execute("""CREATE TRIGGER IF NOT EXISTS invalidateBrowserSessions AFTER UPDATE OF authVersion, enabled ON users
        BEGIN DELETE FROM browserSessions WHERE userId = NEW.id AND (authVersion != NEW.authVersion OR NEW.enabled = 0); END""")


def clearBrowserSessionsFromBackup(connection):
    """Recovery copies never carry login authority, including deleted-page contents."""
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'browserSessions'").fetchone():
        with connection:
            connection.execute("DELETE FROM browserSessions")
        connection.execute("VACUUM")


def retainBrowserSession(connection, tokenDigest, userId, authVersion):
    """Caller owns the identity transaction; its version trigger revokes other sessions."""
    if tokenDigest:
        updated = connection.execute("UPDATE browserSessions SET authVersion = ? WHERE tokenDigest = ? AND userId = ? AND authVersion = ?",
            (authVersion + 1, tokenDigest, userId, authVersion))
        if updated.rowcount != 1:
            raise ValidationError("Session is no longer available. Sign in again.")
