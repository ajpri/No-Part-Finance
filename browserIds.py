"""Resolve bookmarks created before Accounts and Categories had UUID keys."""


def legacyRecordUuid(connection, recordType, legacyId):
    row = connection.execute("""SELECT publicId FROM browserRecordIds
        WHERE ledgerId = currentLedgerId() AND recordType = ? AND recordId = ? AND active = 1""",
        (recordType, legacyId)).fetchone()
    return row["publicId"] if row else None
