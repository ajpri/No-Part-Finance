import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import tests
import database as ledger
from app import createApp
from cliDeletion import deleteTarget
from tests.test_support import signIn
from users import createOwner, createUser


class DailyBackupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="npf-daily-backup-test-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "finance.db"
        self.backups = self.path.parent / "backups"
        ledger.initializeDatabase(self.path)
        with closing(ledger.connectDatabase(self.path)) as connection:
            self.owner = createOwner(connection, "Owner", "owner password", firstName="Owner")
            self.other = createOwner(connection, "Other", "other password", firstName="Other")
            ownerLedger = connection.execute("SELECT ledgerId FROM ledgerAccess WHERE userId = ?", (self.owner,)).fetchone()[0]
            ledger.bindLedger(connection, ownerLedger, "user", self.owner, "Owner")
            ledger.createIntegrationSecret(connection, "Example integration")
            cash = ledger.createAccount(connection, "Synthetic Cash", "cash")
            category = ledger.createCategory(connection, "Synthetic Expense")
            ledger.createTransaction(connection, cash, "2026-11-30", "Saved example", category, "1.23")
            self.fullState = [tuple(row) for row in connection.execute("SELECT id, username, passwordHash FROM users ORDER BY id")]
            self.integrationKeys = [tuple(row) for row in connection.execute("SELECT label, secret FROM integrationSecrets")]
            with connection:
                connection.execute("INSERT INTO browserSessions VALUES (?, ?, 1, 9999999999, ?)",
                                   ("a" * 64, self.owner, "PRIVATE_SESSION_DATA"))

    def onDay(self, day):
        return patch.object(ledger, "date", wraps=date, **{"today.return_value": date.fromisoformat(day)})

    def pathFor(self, day):
        return self.backups / f"finance-daily-{day}.db"

    def openDatabase(self):
        return closing(ledger.connectDatabase(self.path, dailyBackups=True))

    def read(self, path, statement):
        with closing(sqlite3.connect(path)) as connection:
            return connection.execute(statement).fetchall()

    def testQuietReadsAndConcurrentFirstWritesGetOneCompleteSnapshot(self):
        day = "2026-12-01"
        with self.onDay(day), self.openDatabase() as connection:
            connection.execute("SELECT COUNT(*) FROM users").fetchone()
            with connection:
                connection.execute("DELETE FROM users WHERE id = -1")
            self.assertFalse(self.pathFor(day).exists())
            self.assertEqual([], connection.execute("SELECT * FROM dailyBackupState").fetchall())

        barrier = Barrier(2)

        def save(user):
            with self.openDatabase() as connection:
                barrier.wait(timeout=5)
                with connection:
                    connection.execute("UPDATE users SET lastLoginAt = 'updated' WHERE id = ?", (user,))

        with self.onDay(day), patch.object(ledger, "backupDatabaseBeforeWrite", wraps=ledger.backupDatabaseBeforeWrite) as backup:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(save, [self.owner, self.other]))
            self.assertEqual(1, backup.call_count)
        snapshot = self.pathFor(day)
        self.assertEqual([snapshot], sorted(self.backups.iterdir()))
        self.assertEqual(self.fullState, self.read(snapshot, "SELECT id, username, passwordHash FROM users ORDER BY id"))
        self.assertEqual(self.integrationKeys, self.read(snapshot, "SELECT label, secret FROM integrationSecrets"))
        self.assertEqual([(2,)], self.read(snapshot, "SELECT COUNT(*) FROM ledgers"))
        self.assertEqual([(2,)], self.read(snapshot, "SELECT COUNT(*) FROM ledgerAccess"))
        self.assertEqual([("Saved example", -123)], self.read(snapshot, "SELECT description, amountCents FROM transactions"))
        self.assertEqual([(None,), (None,)], self.read(snapshot, "SELECT lastLoginAt FROM users ORDER BY id"))
        self.assertEqual([("updated",), ("updated",)], self.read(self.path, "SELECT lastLoginAt FROM users ORDER BY id"))
        self.assertEqual([(0,)], self.read(snapshot, "SELECT COUNT(*) FROM browserSessions"))
        self.assertNotIn(b"PRIVATE_SESSION_DATA", snapshot.read_bytes())
        self.assertEqual([(1,)], self.read(self.path, "SELECT COUNT(*) FROM browserSessions"))
        self.assertEqual([("ok",)], self.read(snapshot, "PRAGMA integrity_check"))

    def testFailedBackupRetriesWithoutBlockingAndShowsWarningAfterRestart(self):
        firstDay, nextDay = "2026-12-02", "2026-12-03"
        with self.onDay(firstDay), patch.object(ledger, "backupDatabaseBeforeWrite", side_effect=OSError("test backup failure")) as backup:
            application = createApp(self.path, clearSavedSessions=False)
            owner = application.test_client()
            with self.assertLogs(level="WARNING"):
                self.assertEqual(302, signIn(owner).status_code)
            self.assertEqual(2, backup.call_count)
            self.assertEqual("true", owner.get("/api/session").headers["X-Daily-Backup-Failed"])
            self.assertFalse(self.pathFor(firstDay).exists())
            self.assertEqual([], list(self.backups.iterdir()))
        with self.onDay(firstDay):
            restarted = createApp(self.path, clearSavedSessions=False)
            owner = restarted.test_client()
            self.assertEqual(302, signIn(owner).status_code)
            self.assertEqual("true", owner.get("/api/session").headers["X-Daily-Backup-Failed"])
            self.assertFalse(self.pathFor(firstDay).exists())
        with self.onDay(nextDay):
            self.assertEqual("true", owner.get("/api/session").headers["X-Daily-Backup-Failed"])
            self.assertEqual(302, signIn(owner).status_code)
            self.assertEqual("false", owner.get("/api/session").headers["X-Daily-Backup-Failed"])
        self.assertTrue(self.pathFor(nextDay).is_file())

    def testRollbackDoesNotPersistFailedAttemptAndRetentionPreservesOtherFiles(self):
        day = "2026-12-31"
        with self.onDay(day), self.openDatabase() as connection:
            with patch.object(ledger, "backupDatabaseBeforeWrite", side_effect=OSError("test backup failure")), self.assertLogs(level="WARNING"):
                with self.assertRaisesRegex(RuntimeError, "roll back"):
                    with connection:
                        connection.execute("UPDATE users SET lastLoginAt = 'rolled back' WHERE id = ?", (self.owner,))
                        raise RuntimeError("roll back")
            self.assertFalse(ledger.dailyBackupFailure(connection))
            for dayNumber in range(1, 31):
                self.pathFor(f"2026-12-{dayNumber:02d}").touch()
            unrelated = [self.backups / name for name in (
                "pre-delete-example.db", "other-daily-2026-12-01.db", "finance-daily-2000-99-99.db")]
            for entry in unrelated:
                entry.touch()
            with connection:
                connection.execute("UPDATE users SET lastLoginAt = 'saved' WHERE id = ?", (self.owner,))
        self.assertEqual(30, len(list(self.backups.glob("finance-daily-2026-12-*.db"))))
        self.assertFalse(self.pathFor("2026-12-01").exists())
        self.assertTrue(all(entry.is_file() for entry in unrelated))
        self.assertEqual([(None,), (None,)], self.read(self.pathFor(day), "SELECT lastLoginAt FROM users ORDER BY id"))


    def testExistingVerifiedDraftBackupCanCoverTheDayAfterNormalization(self):
        day = "2026-12-06"
        self.backups.mkdir()
        snapshotPath = self.pathFor(day)
        with closing(sqlite3.connect(self.path)) as source, closing(sqlite3.connect(snapshotPath)) as snapshot:
            source.backup(snapshot)
            ledger.clearBrowserSessionsFromBackup(snapshot)
            snapshot.execute("PRAGMA user_version = 33")
        original = snapshotPath.read_bytes()
        with self.onDay(day), self.openDatabase() as connection:
            with connection:
                connection.execute("UPDATE users SET lastLoginAt = 'saved' WHERE id = ?", (self.owner,))
            self.assertFalse(ledger.dailyBackupFailure(connection))
        self.assertEqual(original, snapshotPath.read_bytes())

    def testUpgradeAndFirstCliWriteKeepTheirSeparateRecoveryCopies(self):
        legacy = self.path.parent / "legacy.db"
        with patch.object(ledger, "schemaVersion", 31):
            ledger.initializeDatabase(legacy)
        ledger.initializeDatabase(legacy)
        self.assertEqual(1, len(list(self.backups.glob("pre-migration-v31-to-v32-*.db"))))
        self.assertFalse(list(self.backups.glob("*-daily-*.db")))

        with closing(ledger.connectDatabase(self.path)) as connection:
            ownerLedger = connection.execute("SELECT ledgerId FROM ledgerAccess WHERE userId = ?", (self.owner,)).fetchone()[0]
            ledger.bindLedger(connection, ownerLedger)
            target = createUser(connection, "auditor", "Auditor", "auditor password", firstName="Auditor")
        day = "2027-01-01"
        with self.onDay(day):
            preDeletion = deleteTarget(self.path, "user", target, str(target), self.backups)
        self.assertTrue(preDeletion.is_file())
        self.assertTrue(self.pathFor(day).is_file())
        self.assertIn(("Auditor",), self.read(self.pathFor(day), "SELECT username FROM users"))
        self.assertNotIn(("Auditor",), self.read(self.path, "SELECT username FROM users"))
