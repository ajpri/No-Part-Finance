"""Synthetic checks for the atomic ledger ownership change."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from threading import Barrier
import unittest

import tests  # Enable the test database guard before importing application modules.
import database as ledger
from tests.test_support import SharingFixture


class OwnershipDatabaseTests(SharingFixture, unittest.TestCase):
    def giveOtherMemberAccess(self):
        invitationId = ledger.sendSharingInvitation(self.connection, "Other", "member")
        ledger.decideSharingInvitation(self.connection, invitationId, self.otherOwner, "accept")

    def start(self, now=None):
        version = self.connection.execute("SELECT authVersion FROM users WHERE id = ?", (self.owner,)).fetchone()[0]
        return ledger.startOwnershipTransfer(self.connection, self.otherOwner, "owner password", version, now=now)

    def roles(self, ledgerId=None):
        return {row["userId"]: (row["role"], row["enabled"]) for row in self.connection.execute(
            "SELECT userId, role, enabled FROM ledgerAccess WHERE ledgerId = ?", (ledgerId or self.ledgerId,)
        )}

    def accept(self, transferId, now=None):
        # The recipient can accept from another selected ledger.
        ledger.bindLedger(self.connection, self.otherLedger, "user", self.otherOwner, "Other")
        return ledger.decideOwnershipTransfer(self.connection, transferId, self.otherOwner, "accept", now=now)

    def testVoluntaryTransferPreservesRecordsAndImmediateAuthorization(self):
        self.giveOtherMemberAccess()
        accountId = ledger.createAccount(self.connection, "Synthetic cash", "cash")
        secretId = ledger.createIntegrationSecret(self.connection, "Synthetic key")
        transferId = self.start()
        self.assertEqual(transferId, ledger.sentOwnershipTransfer(self.connection)["id"])
        self.assertEqual(("owner", 1), self.roles()[self.owner])
        self.assertEqual(self.ledgerId, self.accept(transferId))
        self.assertEqual(self.otherLedger, self.connection.ledgerId)
        self.assertEqual(("owner", 1), self.roles()[self.otherOwner])
        self.assertEqual(("member", 1), self.roles()[self.owner])
        self.assertEqual(("owner", 1), self.roles(self.otherLedger)[self.otherOwner])
        self.assertEqual("Synthetic cash", self.connection.execute("SELECT name FROM accounts WHERE id = ?", (accountId,)).fetchone()[0])
        self.assertEqual(self.owner, self.connection.execute("SELECT creatorUserId FROM integrationSecrets WHERE id = ?", (secretId,)).fetchone()[0])

        ledger.bindLedger(self.connection, self.ledgerId, "user", self.owner, "Owner")
        with self.assertRaisesRegex(ledger.ValidationError, "Owner access"):
            ledger.renameLedger(self.connection, "Forbidden rename")
        with self.assertRaisesRegex(ledger.ValidationError, "Owner access"):
            ledger.exportLedgerDatabase(self.connection, self.path.with_name("denied.db"))
        details = self.connection.execute("SELECT actorKind, actorId, beforeValues, afterValues FROM auditEvents WHERE action = 'ownership-transferred'").fetchone()
        self.assertEqual(("user", str(self.otherOwner)), (details["actorKind"], details["actorId"]))
        self.assertEqual("Owner", json.loads(details["beforeValues"])["ownerUsername"])
        self.assertEqual("Other", json.loads(details["afterValues"])["recipientUsername"])

    def testExpiryAndMembershipChangeInvalidateOffers(self):
        self.giveOtherMemberAccess()
        expired = self.start(now=10)
        with self.assertRaisesRegex(ledger.SubmissionConflict, "expired"):
            self.accept(expired, now=604810)
        ledger.bindLedger(self.connection, self.ledgerId, "user", self.owner, "Owner")
        nextOffer = self.start(now=604810)
        ledger.changeSharingAccess(self.connection, self.otherOwner, role="auditor")
        ledger.changeSharingAccess(self.connection, self.otherOwner, role="member")
        with self.assertRaisesRegex(ledger.SubmissionConflict, "no longer pending"):
            self.accept(nextOffer, now=604811)
        self.assertEqual(("owner", 1), self.roles()[self.owner])

    def testAuditFailureRestoresMembershipAndOriginalTrigger(self):
        self.giveOtherMemberAccess()
        transferId = self.start()
        guard = self.connection.execute("SELECT sql FROM sqlite_master WHERE name = 'preserveOwnerAccess'").fetchone()[0]
        self.connection.execute("""CREATE TRIGGER blockOwnershipAudit BEFORE INSERT ON auditEvents
            WHEN NEW.action = 'ownership-transferred' BEGIN SELECT RAISE(ABORT, 'synthetic audit failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic audit failure"):
            self.accept(transferId)
        self.assertEqual(guard, self.connection.execute("SELECT sql FROM sqlite_master WHERE name = 'preserveOwnerAccess'").fetchone()[0])
        self.assertEqual(("owner", 1), self.roles()[self.owner])
        self.assertEqual(("member", 1), self.roles()[self.otherOwner])
        self.assertEqual("Pending", self.connection.execute("SELECT status FROM ownershipTransfers WHERE id = ?", (transferId,)).fetchone()[0])
        with self.assertRaisesRegex(sqlite3.IntegrityError, "Owner membership is immutable"), self.connection:
            self.connection.execute("UPDATE ledgerAccess SET role = 'member' WHERE ledgerId = ? AND userId = ?", (self.ledgerId, self.owner))

    def testConcurrentAcceptanceAndRecoveryCanOnlyChangeOwnershipOnce(self):
        self.giveOtherMemberAccess()
        transferId = self.start()
        ready = Barrier(2)

        def competingOperation(recovery):
            with closing(ledger.connectDatabase(self.path)) as connection:
                ready.wait(timeout=5)
                try:
                    if recovery:
                        return ledger.recoverLedgerOwnership(connection, self.ledgerId, self.owner, self.auditor)
                    ledger.bindLedger(connection, self.otherLedger, "user", self.otherOwner, "Other")
                    return ledger.decideOwnershipTransfer(connection, transferId, self.otherOwner, "accept")
                except ledger.SubmissionConflict:
                    return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(competingOperation, (False, True)))
        self.assertCountEqual((self.ledgerId, None), results)
        self.assertEqual(("member", 1), self.roles()[self.owner])
        self.assertEqual(1, sum(role == "owner" for role, _ in self.roles().values()))

    def testPortableExportOmitsPendingOffers(self):
        self.giveOtherMemberAccess()
        transferId = self.start()
        destination = self.path.with_name("portable.db")
        ledger.exportLedgerDatabase(self.connection, destination)
        with closing(sqlite3.connect(destination)) as portable:
            self.assertEqual(32, portable.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual(0, portable.execute("SELECT count(*) FROM ownershipTransfers").fetchone()[0])
        self.assertEqual("Pending", self.connection.execute("SELECT status FROM ownershipTransfers WHERE id = ?", (transferId,)).fetchone()[0])

    def testSchemaUpgradePreservesExistingOwnerAndCreatesVerifiedBackup(self):
        self.connection.close()
        with closing(sqlite3.connect(self.path)) as older, older:
            older.execute("DROP TABLE ownershipTransfers")
            older.execute("PRAGMA user_version = 33")
        ledger.initializeDatabase(self.path, allowUnpublishedVersion33=True)
        with closing(ledger.connectDatabase(self.path)) as upgraded:
            self.assertEqual(32, upgraded.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual(self.owner, upgraded.execute(
                "SELECT userId FROM ledgerAccess WHERE ledgerId = ? AND role = 'owner'", (self.ledgerId,)
            ).fetchone()[0])
            self.assertEqual(0, upgraded.execute("SELECT count(*) FROM ownershipTransfers").fetchone()[0])
            self.assertTrue(upgraded.execute("SELECT 1 FROM sqlite_master WHERE name = 'preserveOwnerAccess'").fetchone())
        ledger.initializeDatabase(self.path)
        backupPath, = (self.path.parent / "backups").glob("pre-migration-v33-to-v32-*.db")
        with closing(sqlite3.connect(backupPath)) as backup:
            self.assertEqual(33, backup.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual(("ok",), backup.execute("PRAGMA integrity_check").fetchone())
            self.assertIsNone(backup.execute("SELECT 1 FROM sqlite_master WHERE name = 'ownershipTransfers'").fetchone())
