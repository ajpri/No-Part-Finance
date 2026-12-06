import csv
import hashlib
import logging
import json
import re
import os
import sqlite3
import tempfile
import secrets
import time
import sys
import threading
from datetime import date, datetime, timezone
from io import BytesIO, StringIO
from pathlib import Path

from flask import Flask, Response, g, jsonify, request, send_file, send_from_directory, redirect, render_template_string
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from waitress import create_server
from waitress.task import ThreadedTaskDispatcher
from waitress import wasyncore

from packageApplication import PackagingError, applicationVersion, createApplicationPackage
from users import (
    configureOnStartup, manageUsers, check_password_hash, passwordHash,
    defaultLedgerName, configuredUsername, validateProfile, identityNeedsProfile, emailLikeUsername,
    registrationIsExpired, registerUser, admitRegistration, acceptPendingForPolicy,
    saveIdentity, updateProfile, changeOwnPassword, issuePasswordRecovery, resetRecoveredPassword, issueVerification, verifyIdentityCode, IdentityRateLimit,
)
from platformConfiguration import loadConfiguration, synchronizeConfigurationFiles, OperationalLogs, TrustedProxy, ConfigurationError

from database import (
    ValidationError, testDatabaseGuardEnabled,
    renameLedger, accessibleLedgers, createPersonalLedger, sharingAccessList,
    ledgerPreferences, saveLedgerPreferences, ledgerCurrencyOptions, ledgerLocaleOptions,
    formatLedgerMoney, formatLedgerNumber, formatLedgerDate,
    sendSharingInvitation, recipientInvitations, decideSharingInvitation,
    startOwnershipTransfer, receivedOwnershipTransfers, sentOwnershipTransfer, decideOwnershipTransfer,
    changeSharingAccess, InvitationRateLimit,
    localTimestamp, auditLogPage,
    bindLedger, exportLedgerDatabase, setIntegrationState,
    reconcileAccountBalance,
    connectDatabase, dailyBackupFailure, saveDeviceLabel, validateDeviceLabel,
    accountBalances,
    validTransferRows,
    simulatorTransferMapping,
    simulatorTransactionMapping,
    createAccount,
    createBulkTransactions,
    createCategory,
    createTransaction,
    createTransactionWithReimbursement,
    createTemplate,
    budgetTemplateEditVersion,
    createSinkingFundPlan,
    createFlexibleCategoryBudget,
    createExpectedIncomePlan,
    createPlannedCreditPayment,
    createTransfer,
    defaultTransferDescription,
    createSimulatorPlan,
    deleteTransaction,
    deleteTemplate,
    deleteSinkingFundPlan,
    deleteFlexibleCategoryBudget,
    deleteExpectedIncomePlan,
    deletePlannedCreditPayment,
    deleteCategory,
    deleteSimulatorPlan,
    deleteSimulatorRow,
    deleteExecutedSimulatorRows,
    initializeDatabase,
    dashboardReport,
    reportingPeriod,
    lastYearHasTransactions,
    addCalendarMonths,
    schemaVersion,
    deleteSavingsGoal,
    saveSavingsGoal,
    savingsGoalAllocation,
    savingsGoalTargetPreview,
    savingsGoalsSummary,
    saveSimulatorRow,
    sendLedgerEventToSimulator,
    simulatorLedgerMapping,
    setSimulatorRowExecuted,
    recordSimulatorTransaction,
    recordSimulatorTransfer,
    simulatorWorkspace,
    minimumStatus,
    parseMoneyCents,
    setBudgetSettings,
    setPaychecksPerYear,
    setSuggestionRounding,
    setBudgetSuggestionWindows,
    budgetTemplateSuggestions,
    sinkingFundSummary,
    updateAccount,
    updateCategory,
    updateTransaction,
    updateTemplate,
    updateSinkingFundPlan,
    updateFlexibleCategoryBudget,
    updateExpectedIncomePlan,
    updatePlannedCreditPayment,
    updateTransfer,
    updateSimulatorPlan,
    utilizationWarningHelper,
    utilizationStatus,
    createIntegrationSecret,
    updateIntegrationLabel,
    submitPendingEntry,
    pendingReviewRows,
    pendingReviewSummary,
    savePendingReview,
    decidePendingTransactions,
    SubmissionConflict,
    preparePending,
    pendingCounts,
    ledgerMoveSnapshot,
    moveLedgerToPending,
    moneyInputValue,
)


projectDirectory = Path(__file__).resolve().parent
printStylesPath = projectDirectory / "print.css"
databasePath = Path(os.environ.get("FINANCE_DATABASE_PATH", projectDirectory / "finance.db"))
def descriptionSearchKey(description):
    return "".join(character for character in description.casefold() if character.isalnum())


def combinedRecentEvents(rows, limit=5):
    transferRows = {}
    for row in rows:
        if row["transferId"]:
            transferRows.setdefault(row["transferId"], []).append(row)
    handledTransfers = set()
    events = []
    for row in rows:
        transferId = row["transferId"]
        if transferId and transferId not in handledTransfers:
            linked = transferRows[transferId]
            if validTransferRows(linked):
                fromRow, toRow = sorted(linked, key=lambda item: item["amountCents"])
                event = dict(fromRow)
                event.update({
                    "id": max(item["id"] for item in linked),
                    "accountName": f"{fromRow['accountName']} → {toRow['accountName']}",
                    "categoryName": "Transfer", "amountCents": -fromRow["amountCents"],
                    "combinedTransfer": True,
                    "displayAmountCents": -fromRow["amountCents"],
                    "enteredAmountCents": fromRow["amountCents"],
                    "fromAccountId": fromRow["accountId"], "toAccountId": toRow["accountId"],
                    "fromAccountName": fromRow["accountName"], "toAccountName": toRow["accountName"],
                })
                events.append(event)
                handledTransfers.add(transferId)
                if len(events) == limit:
                    break
                continue
        if transferId and transferId in handledTransfers:
            continue
        event = dict(row)
        event["combinedTransfer"] = False
        event["enteredAmountCents"] = (
            -row["amountCents"] if "categoryRole" in row.keys() and row["categoryRole"] == "expense"
            else row["amountCents"]
        )
        event["displayAmountCents"] = (
            row["amountCents"] if transferId or not row["categoryName"] or ("categoryRole" in row.keys() and row["categoryRole"] == "income")
            else -row["amountCents"]
        )
        events.append(event)
        if len(events) == limit:
            break
    return events


def accountEligibility(account):
    return {
        "ordinaryEligible": bool(account["active"] and account["accountClass"] != "system"),
        "transferEligible": bool(account["active"]),
    }


def createApp(databasePathOverride=None, configurationDirectory=None, clearSavedSessions=True):
    app = Flask(__name__, static_folder=None)
    activeDatabasePath = Path(databasePathOverride or databasePath)
    configurationDirectory = Path(configurationDirectory or (activeDatabasePath.parent if databasePathOverride or testDatabaseGuardEnabled else projectDirectory))
    operationalLogs = OperationalLogs(configurationDirectory)
    try:
        configuration = loadConfiguration(configurationDirectory)
        synchronizeConfigurationFiles(configurationDirectory, operationalLogs)
    except ConfigurationError as error:
        operationalLogs.write("startup", str(error))
        raise
    app.config["PLATFORM_CONFIGURATION"] = configuration
    app.config["OPERATIONAL_LOGS"] = operationalLogs
    app.wsgi_app = TrustedProxy(app.wsgi_app, configuration["trustedProxyAddresses"], operationalLogs)
    try:
        initializeDatabase(activeDatabasePath)
    except Exception:
        operationalLogs.write("startup", "Database setup or upgrade failed. The server was not started. Check the terminal and retain the verified backup for recovery.")
        raise
    operationalLogs.write("startup", f"No Part Finance {applicationVersion} initialized successfully. Database schema {schemaVersion} is ready.")
    app.config["DATABASE_PATH"] = str(activeDatabasePath)
    app.config["PACKAGE_OUTPUT_DIRECTORY"] = str(projectDirectory / "packages")
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
    persistentLogins = configuration["persistLoginOnRestart"]
    if not persistentLogins and clearSavedSessions:
        startupConnection = connectDatabase(activeDatabasePath, dailyBackups=True)
        try:
            if startupConnection.execute("SELECT 1 FROM browserSessions LIMIT 1").fetchone():
                with startupConnection:
                    startupConnection.execute("DELETE FROM browserSessions")
        finally:
            startupConnection.close()
    sessions = {}
    loginAttempts = {}
    usernameAttempts = {}
    authenticationLock = threading.RLock()
    dummyPasswordHash = passwordHash(secrets.token_urlsafe(32))

    def sessionKey(token):
        return hashlib.sha256(token.encode("utf-8")).hexdigest() if token else None

    def sessionSnapshot(value):
        return json.dumps({key: field for key, field in value.items() if key not in {"userId", "authVersion", "expiresAt"}})

    def insertPersistentSession(connection, key, value):
        if not persistentLogins or not value.get("userId"):
            return
        inserted = connection.execute("""INSERT OR IGNORE INTO browserSessions(tokenDigest,userId,authVersion,expiresAt,snapshot)
            SELECT ?,id,authVersion,?,? FROM users WHERE id = ? AND authVersion = ? AND enabled = 1 AND passwordSetupRequired = 0 AND deleted = 0 AND registrationExpired = 0""",
            (key, value["expiresAt"], sessionSnapshot(value), value["userId"], value["authVersion"]))
        if not inserted.rowcount and not connection.execute("SELECT 1 FROM browserSessions WHERE tokenDigest = ? AND userId = ? AND authVersion = ?", (key, value["userId"], value["authVersion"])).fetchone():
            raise ValidationError("Your account changed. Sign in again.")

    def refreshPersistentSessions(connection, now):
        if not persistentLogins:
            return
        expiredSessions = """FROM browserSessions WHERE expiresAt <= ? OR NOT EXISTS (
            SELECT 1 FROM users u WHERE u.id = browserSessions.userId AND u.authVersion = browserSessions.authVersion
            AND u.enabled = 1 AND u.passwordSetupRequired = 0 AND u.deleted = 0 AND u.registrationExpired = 0)"""
        if connection.execute("SELECT 1 " + expiredSessions + " LIMIT 1", (now,)).fetchone():
            with connection:
                connection.execute("DELETE " + expiredSessions, (now,))
        restored = {}
        for row in connection.execute("SELECT * FROM browserSessions").fetchall():
            try:
                value = dict(json.loads(row["snapshot"]), userId=row["userId"], authVersion=row["authVersion"], expiresAt=row["expiresAt"])
                if not {"id", "csrfToken", "client", "lastIp", "signedInAt", "lastActiveAt", "installationId"}.issubset(value):
                    raise ValueError()
            except (ValueError, TypeError):
                with connection:
                    connection.execute("DELETE FROM browserSessions WHERE tokenDigest = ?", (row["tokenDigest"],))
                continue
            key = row["tokenDigest"]
            # Keep object identity for requests already using this session under the lock.
            if key in sessions:
                value["lastActiveAt"] = max(value["lastActiveAt"], sessions[key].get("lastActiveAt", 0))
                if sessions[key].get("registrationWelcome") is False:
                    value["registrationWelcome"] = False
                sessions[key].update(value)
            else:
                sessions[key] = value
            restored[key] = value
        for key in [key for key, value in sessions.items() if value.get("userId") and key not in restored]:
            del sessions[key]

    def discardSession(key):
        if persistentLogins and key:
            with getDatabase() as connection:
                connection.execute("DELETE FROM browserSessions WHERE tokenDigest = ?", (key,))
        sessions.pop(key, None)

    @app.after_request
    def showDailyBackupStatus(response):
        if response.status_code < 500 and request.path.startswith("/api/") and (g.get("user") or {}).get("role") == "owner":
            try:
                response.headers["X-Daily-Backup-Failed"] = "true" if dailyBackupFailure(getDatabase()) else "false"
            except sqlite3.Error:
                logging.warning("Could not read the daily database backup status.")
        return response

    @app.after_request
    def persistSessionActivity(response):
        # UPDATE cannot resurrect a session revoked by another request/process.
        key = sessionKey(request.cookies.get("npfSession"))
        value = g.get("browserSession")
        if persistentLogins and value and value.get("userId") and response.status_code < 500:
            with authenticationLock:
                if sessions.get(key) is value:
                    try:
                        connection = getDatabase()
                        if connection.in_transaction:
                            logging.warning("Skipped session activity while a request transaction remains open.")
                            return response
                        with connection:
                            connection.execute("""UPDATE browserSessions SET snapshot = ? WHERE tokenDigest = ? AND userId = ? AND authVersion = ?
                                AND EXISTS (SELECT 1 FROM users WHERE id = ? AND authVersion = ? AND enabled = 1)""",
                                (sessionSnapshot(value), key, value["userId"], value["authVersion"], value["userId"], value["authVersion"]))
                    except sqlite3.Error:
                        # Activity bookkeeping must not turn a committed financial write into a failed response.
                        logging.warning("Could not save session activity; the original expiry and authorization still apply.")
        return response

    def identityPage(mode, message="", fields=None, status=200):
        return render_template_string((projectDirectory / "index.html").read_text(),
            mode=mode, title={"signIn": "Sign In", "register": "Register", "profile": "Complete account", "verify": "Verify email", "welcome": "Welcome", "forgotPassword": "Forgot password", "resetPassword": "Reset password", "recoveryComplete": "Password reset"}.get(mode, "Setup"),
            csrfToken=g.browserSession["csrfToken"] if g.browserSession else "",
            registrationEnabled=configuration["allowWebRegistration"], recoveryEnabled=configuration["allowWebPasswordRecovery"], version=applicationVersion,
            message=message or "", fields=fields or {},
            migrateUsername=bool(g.get("user") and configuration["enforceEmailUsernames"] and not emailLikeUsername(g.user["username"])),
            migrationChallenge=bool(g.get("user") and getDatabase().execute("SELECT 1 FROM verificationChallenges WHERE userId = ? AND purpose = 'migration' AND consumedAt IS NULL", (g.user["id"],)).fetchone())), status

    def authenticationPage(message=None, csrfToken=None, status=200):
        return identityPage("signIn" if csrfToken else "unconfigured", message or "", status=status)

    def sessionMetadata():
        agent = request.headers.get("User-Agent", "")[:512]
        browser = next((label for token, label in [("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("FxiOS/", "Firefox"), ("Chrome/", "Chrome"), ("CriOS/", "Chrome"), ("Safari/", "Safari")] if token in agent), None)
        operatingSystem = next((label for token, label in [("Android", "Android"), ("iPhone", "iOS"), ("iPad", "iPadOS"), ("Windows", "Windows"), ("Macintosh", "macOS"), ("Linux", "Linux")] if token in agent), None)
        now = time.time()
        installationId = request.cookies.get("npfInstallation", "")
        if len(installationId) != 43 or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for character in installationId):
            installationId = secrets.token_urlsafe(32)
        return {"installationId": installationId, "id": secrets.token_urlsafe(18), "client": " / ".join(value for value in (browser, operatingSystem) if value) or "Unknown client", "lastIp": request.remote_addr or "Unknown", "signedInAt": now, "lastActiveAt": now}

    def establishSession(user, welcome=False, expiresAt=None):
        now = time.time()
        token = secrets.token_urlsafe(32)
        with authenticationLock:
            discardSession(sessionKey(request.cookies.get("npfSession")))
            sessions[sessionKey(token)] = {"userId": user["id"], "authVersion": user["authVersion"],
                "expiresAt": expiresAt or now + 168 * 3600, "csrfToken": secrets.token_urlsafe(32),
                "registrationWelcome": welcome, **sessionMetadata()}
            if expiresAt and g.browserSession:
                for key in ("id", "client", "lastIp", "signedInAt", "lastActiveAt", "installationId"):
                    sessions[sessionKey(token)][key] = g.browserSession.get(key, sessions[sessionKey(token)][key])
            if persistentLogins:
                with getDatabase() as connection:
                    insertPersistentSession(connection, sessionKey(token), sessions[sessionKey(token)])
        return token

    def identityDestination(user, browserSession=None):
        if user["verificationStatus"] == "pending":
            return "/verify"
        if identityNeedsProfile(user, configuration):
            return "/complete-profile"
        if browserSession and browserSession.get("registrationWelcome"):
            return "/welcome"
        return "/"

    def finishIdentityChange(destination=None):
        user = getDatabase().execute("SELECT * FROM users WHERE id = ?", (g.user["id"],)).fetchone()
        if not user or not user["enabled"] or user["passwordSetupRequired"] or user["authVersion"] != g.user["authVersion"] + 1:
            raise ValidationError("Your account changed. Sign in again.")
        # Never extend the fixed login lifetime while upgrading a restricted session.
        with authenticationLock:
            for oldToken in [key for key, value in sessions.items() if value.get("userId") == user["id"] and key != sessionKey(request.cookies.get("npfSession"))]:
                del sessions[oldToken]
            token = establishSession(user, g.browserSession.get("registrationWelcome", False), g.browserSession["expiresAt"])
        return setSessionCookie(redirect(destination or identityDestination(user, sessions[sessionKey(token)])), token, max(1, int(sessions[sessionKey(token)]["expiresAt"] - time.time())))

    def setSessionCookie(response, token, maxAge):

        installationId = sessions.get(sessionKey(token), {}).get("installationId")
        if installationId:
            response.set_cookie("npfInstallation", installationId, max_age=365 * 86400, httponly=True, secure=request.is_secure, samesite="Lax")
        response.set_cookie("npfSession", token, max_age=maxAge, httponly=True, secure=request.is_secure, samesite="Lax")
        return response

    def csrfValid():
        received = request.form.get("csrfToken") or request.headers.get("X-CSRF-Token", "")
        return bool(g.browserSession and received and secrets.compare_digest(received, g.browserSession["csrfToken"]))

    @app.before_request
    def authorizeRequest():
        g.user = None
        g.integration = None
        g.browserSession = None
        if request.endpoint in {"robots", "styles", "javascript", "apiDocumentation", "openApiDocument", "webAppManifest", "themeJavascript", "pwaIcon", "authenticationJavascript", "serviceWorker", "offlineJavascript", "offlineShell", "pwaPolicy"} or request.endpoint is None:
            return None
        connection = getDatabase()
        if not connection.execute("SELECT 1 FROM ledgerAccess WHERE role = 'owner'").fetchone():
            message = "No Part Finance is not configured. An Owner is required before you can sign in. From the application folder, run startWindows.bat manage-users (Windows) or ./startLinux.sh manage-users (Linux) in a terminal and choose Create Owner. After setup, reload this page."
            if request.path.startswith("/api/") or request.path == "/health":
                return jsonify({"error": message}), 503
            return authenticationPage(message, status=503)
        authorizationParts = request.headers.get("Authorization", "").split(None, 1)
        isBearer = bool(authorizationParts and authorizationParts[0].lower() == "bearer")
        if request.path.startswith("/api/integration/"):
            secret = authorizationParts[1] if isBearer and len(authorizationParts) == 2 else ""
            if secret:
                g.integration = connection.execute("SELECT id, label, ledgerId FROM integrationSecrets WHERE secret = ? AND active = 1 AND revoked = 0 AND credentialAvailable = 1 AND EXISTS (SELECT 1 FROM ledgerAccess creator JOIN users cu ON cu.id = creator.userId WHERE creator.userId = integrationSecrets.creatorUserId AND creator.ledgerId = integrationSecrets.ledgerId AND creator.enabled = 1 AND cu.enabled = 1 AND cu.passwordSetupRequired = 0 AND creator.role IN ('owner', 'member')) AND EXISTS (SELECT 1 FROM ledgerAccess a JOIN users u ON u.id = a.userId WHERE a.ledgerId = integrationSecrets.ledgerId AND a.role = 'owner' AND a.enabled = 1 AND u.enabled = 1)", (secret,)).fetchone()
            if not g.integration:
                return jsonify({"error": "Valid integration Bearer authentication required"}), 401
            bindLedger(connection, g.integration["ledgerId"], "integration", g.integration["id"], g.integration["label"])
            return None
        # A proxy's Basic/Digest header is not an integration credential and grants
        # no app access. Browser requests still require the normal session and CSRF.
        if isBearer:
            return jsonify({"error": "Integration credentials cannot access browser operations"}), 403
        token = sessionKey(request.cookies.get("npfSession"))
        now = time.time()
        with authenticationLock:
            refreshPersistentSessions(connection, now)
            for expiredToken in [key for key, value in sessions.items() if value["expiresAt"] <= now]:
                del sessions[expiredToken]
            g.browserSession = sessions.get(token)
        g.accessibleLedgers = []
        if g.browserSession and g.browserSession.get("userId"):
            user = connection.execute("SELECT *, enabled AS loginEnabled FROM users WHERE id = ?", (g.browserSession["userId"],)).fetchone()
            if user and user["loginEnabled"] and not user["passwordSetupRequired"] and not registrationIsExpired(user) and user["authVersion"] == g.browserSession["authVersion"]:
                with authenticationLock:
                    # Recheck after the DB lookup: a concurrent logout may have
                    # removed the session while this request was authenticating.
                    if sessions.get(token) is not g.browserSession:
                        return jsonify({"error": "Sign In required"}), 401
                    g.browserSession["lastIp"] = request.remote_addr or "Unknown"
                    if request.headers.get("X-Background-Request") != "true":
                        g.browserSession["lastActiveAt"] = max(now, g.browserSession["lastActiveAt"])
                g.accessibleLedgers = accessibleLedgers(connection, user["id"])
                requestedLedger = request.headers.get("X-Ledger-ID") or request.args.get("ledger")
                if request.headers.get("X-Ledger-ID") and request.args.get("ledger") and request.headers["X-Ledger-ID"] != request.args["ledger"]:
                    return jsonify({"error": "Conflicting ledger selection"}), 409
                selected = next((item for item in g.accessibleLedgers if item["id"] == requestedLedger), None) if requestedLedger else next((item for item in g.accessibleLedgers if item["role"] == "owner"), g.accessibleLedgers[0] if g.accessibleLedgers else None)
                g.user = {**dict(user), "ledgerId": selected["id"] if selected else None, "role": selected["role"] if selected else None}
                if selected:
                    bindLedger(connection, selected["id"], "user", user["id"], user["username"])
                else:
                    connection.actorKind, connection.actorId, connection.actorLabel = "user", user["id"], user["username"]
        if request.endpoint in {"signIn", "register", "forgotPassword", "resetPassword"}:
            return None
        if not g.user:
            if request.path.startswith("/api/") or request.path == "/health":
                return jsonify({"error": "Sign In required"}), 401
            return redirect("/sign-in")
        if g.user["verificationStatus"] == "pending" or identityNeedsProfile(g.user, configuration):
            if request.endpoint not in {"completeProfile", "verifyCode", "resendCode", "logOut"}:
                if request.path.startswith("/api/") or request.path == "/health":
                    return jsonify({"error": "Complete account verification and required profile fields before using the application"}), 403
                return redirect(identityDestination(g.user))
        isMutation = request.method not in {"GET", "HEAD", "OPTIONS"}
        identityEndpoints = {"sessionDetails", "ledgers", "invitations", "invitationDecision", "ownershipTransfers", "ownershipTransferDecision", "logOut", "completeProfile", "verifyCode", "resendCode", "registrationWelcome", "ownAccount", "saveOwnName", "saveOwnPassword", "ownSessions", "renameOwnSessionDevice", "revokeOwnSessions", "ownNotificationDevices", "disableOwnNotifications", "renameOwnNotificationDevice"}
        identityOnly = request.endpoint in identityEndpoints and not (request.endpoint == "invitations" and isMutation)
        ledgerRead = request.path.startswith("/api/") or request.endpoint == "browserPrintReport"
        if ledgerRead and len(g.accessibleLedgers) > 1 and not (request.headers.get("X-Ledger-ID") or request.args.get("ledger")) and not identityOnly:
            return jsonify({"error": "Select a ledger for this request"}), 409
        if not g.user["ledgerId"] and ledgerRead and request.endpoint not in identityEndpoints:
            return jsonify({"error": "No access to the selected ledger"}), 403
        ownerOnly = request.endpoint in {"downloadBackup", "downloadApplicationPackage", "sharingMember", "cancelInvitation", "offerOwnershipTransfer", "cancelOwnershipTransfer", "updateLedgerPreferences"} or (request.endpoint == "saveLedgerName" and isMutation) or (request.endpoint == "invitations" and isMutation)
        if ownerOnly and g.user["role"] != "owner":
            return jsonify({"error": "Owner access required"}), 403
        auditorRestricted = {"integrationSecrets", "editIntegrationLabel", "revealIntegrationSecret", "revokeIntegrationSecret", "changeIntegrationState", "reviewPending", "pendingStatus", "pushEnrollment", "savePendingRow", "previewPending", "summarizePending", "decidePending", "transactionPendingSnapshot", "transferPendingSnapshot"}
        nonpersistentPosts = {"evaluateMoneyExpression", "accountMinimumHelper", "accountUtilizationWarningHelper", "logOut", "ledgers", "invitationDecision", "ownershipTransferDecision", "completeProfile", "verifyCode", "resendCode", "registrationWelcome", "ownAccount", "saveOwnName", "saveOwnPassword", "ownSessions", "renameOwnSessionDevice", "revokeOwnSessions", "ownNotificationDevices", "disableOwnNotifications", "renameOwnNotificationDevice"}
        if g.user["role"] == "auditor" and (request.endpoint in auditorRestricted or (isMutation and request.endpoint not in nonpersistentPosts)):
            return jsonify({"error": "Read-only Auditor access"}), 403
        if isMutation and not csrfValid():
            return jsonify({"error": "CSRF validation failed. Reload and try again."}), 403

    @app.route("/sign-in", methods=["GET", "POST"])
    def signIn():
        if request.method == "GET":
            token = secrets.token_urlsafe(32)
            csrfToken = secrets.token_urlsafe(32)
            with authenticationLock:
                discardSession(sessionKey(request.cookies.get("npfSession")))
                sessions[sessionKey(token)] = {"expiresAt": time.time() + 600, "csrfToken": csrfToken}
                g.browserSession = sessions[sessionKey(token)]
            response = app.make_response(authenticationPage(csrfToken=csrfToken))
            return setSessionCookie(response, token, 600)
        if not csrfValid():
            return authenticationPage("Sign In form expired. Reload and try again.", status=403)
        username = request.form.get("username", "").strip().casefold()
        password = request.form.get("password", "")
        address = request.remote_addr or "unknown"
        # Hold the lock through verification: concurrent attempts cannot pass a
        # shared threshold using stale counts or erase another request's failure.
        with authenticationLock:
            now = time.time()
            for key in [key for key, attempts in loginAttempts.items() if now - attempts[0] >= 60]:
                del loginAttempts[key]
            for key in [key for key, attempts in usernameAttempts.items() if now >= attempts[1]]:
                del usernameAttempts[key]
            attempts = loginAttempts.setdefault(address, [now, 0])
            failures, until = usernameAttempts.get(username, (0, now + 300))
            if attempts[1] >= 5 or failures >= 5:
                return authenticationPage("Unable to sign in. Try again later.", csrfToken=g.browserSession["csrfToken"], status=429)
            attempts[1] += 1
            connection = getDatabase()
            user = connection.execute("SELECT * FROM users WHERE usernameKey = ?", (username,)).fetchone()
            valid = len(password) <= 128 and check_password_hash(user["passwordHash"] if user else dummyPasswordHash, password)
            if not user or not valid or not user["enabled"] or user["passwordSetupRequired"] or registrationIsExpired(user):
                failures += 1
                usernameAttempts[username] = (failures, now + 300 if failures == 5 else until)
                return authenticationPage("Invalid username or password.", csrfToken=g.browserSession["csrfToken"], status=401)
            if user["verificationStatus"] == "pending" and not configuration["requireRegistrationVerification"]:
                connection.actorKind, connection.actorId, connection.actorLabel = "user", str(user["id"]), user["username"]
                originalVersion = user["authVersion"]
                try:
                    acceptPendingForPolicy(connection, user["id"], expectedVersion=originalVersion)
                except ValidationError:
                    return authenticationPage("Invalid username or password.", csrfToken=g.browserSession["csrfToken"], status=401)
                user = connection.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
                if not user or user["authVersion"] != originalVersion + 1:
                    return authenticationPage("Invalid username or password.", csrfToken=g.browserSession["csrfToken"], status=401)
            token = secrets.token_urlsafe(32)
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                currentUser = connection.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
                if not currentUser or not currentUser["enabled"] or currentUser["passwordSetupRequired"] or currentUser["authVersion"] != user["authVersion"] or registrationIsExpired(currentUser):
                    return authenticationPage("Invalid username or password.", csrfToken=g.browserSession["csrfToken"], status=401)
                connection.execute("UPDATE users SET lastLoginAt = ? WHERE id = ?", (datetime.fromtimestamp(now, timezone.utc).isoformat(), user["id"]))
                value = {"userId": user["id"], "authVersion": user["authVersion"], "expiresAt": now + 168 * 3600, "csrfToken": secrets.token_urlsafe(32), "registrationWelcome": bool(user["registrationCreatedAt"] and user["verificationStatus"] == "pending"), **sessionMetadata()}
                if persistentLogins:
                    connection.execute("DELETE FROM browserSessions WHERE tokenDigest = ?", (sessionKey(request.cookies.get("npfSession")),))
                insertPersistentSession(connection, sessionKey(token), value)
            sessions.pop(sessionKey(request.cookies.get("npfSession")), None)
            sessions[sessionKey(token)] = value
            loginAttempts.pop(address, None)
            usernameAttempts.pop(username, None)
        return setSessionCookie(redirect(identityDestination(user, sessions[sessionKey(token)])), token, 168 * 3600)

    def recoveryPage(mode, message="", fields=None, status=200):
        if not configuration["allowWebPasswordRecovery"]:
            return identityPage("unconfigured", "Web password recovery is disabled.", status=403)
        if not g.browserSession:
            token = secrets.token_urlsafe(32)
            with authenticationLock:
                sessions[sessionKey(token)] = {"expiresAt": time.time() + 1800, "csrfToken": secrets.token_urlsafe(32)}
                g.browserSession = sessions[sessionKey(token)]
            return setSessionCookie(app.make_response(identityPage(mode, message, fields, status)), token, 1800)
        return identityPage(mode, message, fields, status)

    @app.route("/forgot-password", methods=["GET", "POST"])
    def forgotPassword():
        if not configuration["allowWebPasswordRecovery"] or request.method == "GET":
            return recoveryPage("forgotPassword")
        if not csrfValid():
            return recoveryPage("forgotPassword", "Form expired. Reload and try again.", status=403)
        message = issuePasswordRecovery(getDatabase(), request.form.get("username", ""), request.remote_addr or "unknown")
        return recoveryPage("forgotPassword", message)

    @app.route("/reset-password", methods=["GET", "POST"])
    def resetPassword():
        if not configuration["allowWebPasswordRecovery"] or request.method == "GET":
            return recoveryPage("resetPassword")
        if not csrfValid():
            return recoveryPage("resetPassword", "Form expired. Open your reset link again.", status=403)
        token = request.form.get("token", "")
        try:
            with authenticationLock:
                userId = resetRecoveredPassword(getDatabase(), token, request.form.get("newPassword", ""), request.form.get("confirmation", ""))
                for sessionToken in [key for key, value in sessions.items() if value.get("userId") == userId]:
                    del sessions[sessionToken]
            response = app.make_response(identityPage("recoveryComplete", "Password reset. Sign in with your new password."))
            if not g.browserSession.get("userId") or g.browserSession.get("userId") == userId:
                with authenticationLock:
                    discardSession(sessionKey(request.cookies.get("npfSession")))
                response.delete_cookie("npfSession", secure=request.is_secure, httponly=True, samesite="Lax")
            return response
        except ValidationError as error:
            # Token stays in the hidden POST field for correction, never in a URL.
            return recoveryPage("resetPassword", str(error), {"token": token}, status=400)

    @app.post("/api/logout")
    def logOut():
        with authenticationLock:
            current = sessions.get(sessionKey(request.cookies.get("npfSession")))
            if current:
                from push import removeInstallations
                connection = getDatabase()
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    removeInstallations(connection, g.user["id"], [current.get("installationId")])
                    if persistentLogins:
                        connection.execute("DELETE FROM browserSessions WHERE tokenDigest = ? AND userId = ?", (sessionKey(request.cookies.get("npfSession")), g.user["id"]))
            sessions.pop(sessionKey(request.cookies.get("npfSession")), None)
        response = redirect("/sign-in") if request.form else jsonify({"status": "ok"})
        response.delete_cookie("npfSession", secure=request.is_secure, httponly=True, samesite="Lax")
        return response

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if not configuration["allowWebRegistration"]:
            return identityPage("unconfigured", "Web registration is disabled.", status=403)
        if g.user:
            return redirect(identityDestination(g.user, g.browserSession))
        if request.method == "GET":
            if not g.browserSession:
                token = secrets.token_urlsafe(32)
                with authenticationLock:
                    sessions[sessionKey(token)] = {"expiresAt": time.time() + 600, "csrfToken": secrets.token_urlsafe(32)}
                    g.browserSession = sessions[sessionKey(token)]
                return setSessionCookie(app.make_response(identityPage("register")), token, 600)
            return identityPage("register")
        if not csrfValid():
            return identityPage("register", "Registration form expired. Reload and try again.", status=403)
        fields = {key: request.form.get(key, "") for key in ("username", "firstName", "lastName")}
        try:
            # Admitted validation failures count; blocked retries never hash passwords.
            admitRegistration(getDatabase(), request.remote_addr or "unknown")
            userId = registerUser(getDatabase(), fields["username"], fields["firstName"], fields["lastName"], request.form.get("password", ""), request.form.get("confirmation", ""))
        except ValidationError as error:
            response = app.make_response(identityPage("register", str(error), fields, 429 if isinstance(error, IdentityRateLimit) else 400))
            if isinstance(error, IdentityRateLimit):
                response.headers["Retry-After"] = str(error.retryAfter)
            return response
        user = getDatabase().execute("SELECT * FROM users WHERE id = ?", (userId,)).fetchone()
        token = establishSession(user, welcome=True)
        message = ""
        if user["verificationStatus"] == "pending":
            try:
                message = issueVerification(getDatabase(), userId, request.remote_addr or "unknown")
            except ValidationError as error:
                message = str(error)
            sessions[sessionKey(token)]["verificationMessage"] = message
        return setSessionCookie(redirect(identityDestination(user, sessions[sessionKey(token)])), token, 168 * 3600)

    @app.route("/complete-profile", methods=["GET", "POST"])
    def completeProfile():
        if g.user["verificationStatus"] == "pending":
            return redirect("/verify")
        if not identityNeedsProfile(g.user, configuration):
            return redirect(identityDestination(g.user, g.browserSession))
        connection = getDatabase()
        challenge = connection.execute("SELECT * FROM verificationChallenges WHERE userId = ? AND purpose = 'migration' AND consumedAt IS NULL", (g.user["id"],)).fetchone()
        fields = {key: challenge["address"] if key == "username" and challenge else challenge[key] if challenge else g.user[key] for key in ("username", "firstName", "lastName")}
        if request.method == "GET":
            return identityPage("profile", fields=fields)
        fields = {key: request.form.get(key, g.user[key] if key == "username" else "") for key in ("username", "firstName", "lastName")}
        if not (configuration["enforceEmailUsernames"] and not emailLikeUsername(g.user["username"])):
            fields["username"] = g.user["username"]
        try:
            username = configuredUsername(connection, fields["username"])
            firstName, lastName = validateProfile(fields["firstName"], fields["lastName"])
            if configuration["requireRegistrationVerification"] and username != g.user["username"]:
                # A changed proposed address supersedes its old code even if sending is limited.
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    current = connection.execute("SELECT authVersion, enabled FROM users WHERE id = ?", (g.user["id"],)).fetchone()
                    if not current or not current["enabled"] or current["authVersion"] != g.browserSession["authVersion"]:
                        raise ValidationError("Your account changed. Sign in again.")
                    connection.execute("DELETE FROM verificationChallenges WHERE userId = ? AND purpose = 'migration' AND address != ?", (g.user["id"], username))
                message = issueVerification(connection, g.user["id"], request.remote_addr or "unknown", purpose="migration", firstName=firstName, lastName=lastName, proposedUsername=username, expectedVersion=g.browserSession["authVersion"])
                g.browserSession["verificationMessage"] = message
                return redirect("/verify")
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                current = connection.execute("SELECT authVersion FROM users WHERE id = ?", (g.user["id"],)).fetchone()
                if current["authVersion"] != g.browserSession["authVersion"]:
                    raise ValidationError("Your account changed. Sign in again.")
                saveIdentity(connection, g.user["id"], username, firstName, lastName)
                connection.execute("DELETE FROM verificationChallenges WHERE userId = ?", (g.user["id"],))
            return finishIdentityChange()
        except ValidationError as error:
            return identityPage("profile", str(error), fields, 429 if isinstance(error, IdentityRateLimit) else 400)

    @app.route("/verify", methods=["GET", "POST"])
    def verifyCode():
        connection = getDatabase()
        challenge = connection.execute("SELECT * FROM verificationChallenges WHERE userId = ? AND consumedAt IS NULL", (g.user["id"],)).fetchone()
        if g.user["verificationStatus"] != "pending" and not challenge:
            return redirect(identityDestination(g.user, g.browserSession))
        if request.method == "GET":
            return identityPage("verify", g.browserSession.pop("verificationMessage", ""))
        try:
            verifyIdentityCode(connection, g.user["id"], request.form.get("code", ""), expectedVersion=g.browserSession["authVersion"])
            return finishIdentityChange()
        except ValidationError as error:
            response = app.make_response(identityPage("verify", str(error), status=429 if isinstance(error, IdentityRateLimit) else 400))
            if isinstance(error, IdentityRateLimit):
                response.headers["Retry-After"] = str(error.retryAfter)
            return response

    @app.post("/verify/resend")
    def resendCode():
        challenge = getDatabase().execute("SELECT purpose FROM verificationChallenges WHERE userId = ? AND consumedAt IS NULL", (g.user["id"],)).fetchone()
        try:
            purpose = challenge["purpose"] if challenge else "registration" if g.user["verificationStatus"] == "pending" else "migration"
            message = issueVerification(getDatabase(), g.user["id"], request.remote_addr or "unknown", purpose=purpose, expectedVersion=g.browserSession["authVersion"])
            return identityPage("verify", message)
        except ValidationError as error:
            return identityPage("verify", str(error), status=429 if isinstance(error, IdentityRateLimit) else 400)

    @app.route("/welcome", methods=["GET", "POST"])
    def registrationWelcome():
        if not g.browserSession.get("registrationWelcome"):
            return redirect("/")
        if request.method == "GET":
            return identityPage("welcome")
        if request.form.get("choice") not in {"yes", "no"}:
            raise ValidationError("Choose Yes or No")
        g.browserSession["registrationWelcome"] = False
        return redirect("/?createLedger=1" if request.form["choice"] == "yes" else "/")

    @app.get("/api/session")
    def sessionDetails():
        return {"userId": g.user["id"], "role": g.user["role"], "username": g.user["username"], "firstName": g.user["firstName"], "lastName": g.user["lastName"], "csrfToken": g.browserSession["csrfToken"], "expiresAt": g.browserSession["expiresAt"], "ledgerId": g.user["ledgerId"], "ledgers": g.accessibleLedgers, "ledgerPreferences": ledgerPreferences(getDatabase()) if g.user["ledgerId"] else None, "defaultLedgerName": defaultLedgerName(g.user["firstName"], g.user["lastName"])}

    def accountDetails():
        user = getDatabase().execute("SELECT id, username, firstName, lastName FROM users WHERE id = ?", (g.user["id"],)).fetchone()
        return {"userId": user["id"], "username": user["username"], "firstName": user["firstName"], "lastName": user["lastName"], "allowAccountSelfService": configuration["allowAccountSelfService"]}

    @app.get("/api/account")
    def ownAccount():
        return jsonify(accountDetails())

    def saveOwnAccount(passwordChange=False):
        if not configuration["allowAccountSelfService"]:
            return jsonify({"error": "Account self-service is disabled"}), 403
        submitted = request.get_json(silent=True)
        expectedFields = {"currentPassword", "newPassword", "confirmation"} if passwordChange else {"firstName", "lastName"}
        if not isinstance(submitted, dict) or set(submitted) != expectedFields:
            raise ValidationError("Submit the required account fields")
        with authenticationLock:
            currentToken = sessionKey(request.cookies.get("npfSession"))
            if sessions.get(currentToken) is not g.browserSession:
                return jsonify({"error": "Sign In required"}), 401
            if passwordChange:
                removedInstallations = [value.get("installationId") for key, value in sessions.items() if value.get("userId") == g.user["id"] and key != currentToken and value.get("installationId") != g.browserSession.get("installationId")]
                changeOwnPassword(getDatabase(), g.user["id"], submitted["currentPassword"], submitted["newPassword"], submitted["confirmation"], g.browserSession["authVersion"], removedInstallations, retainedSession=currentToken if persistentLogins else None)
            else:
                updateProfile(getDatabase(), g.user["id"], submitted["firstName"], submitted["lastName"], expectedVersion=g.browserSession["authVersion"], retainedSession=currentToken if persistentLogins else None)
            # The database invalidation is authoritative. Retain only the completing
            # session and its original fixed expiry after the atomic audit succeeds.
            g.browserSession["authVersion"] += 1
            for token in [key for key, value in sessions.items() if value.get("userId") == g.user["id"] and key != currentToken]:
                del sessions[token]
        return jsonify({"status": "ok", "csrfToken": g.browserSession["csrfToken"], **accountDetails()})

    @app.put("/api/account/name")
    def saveOwnName():
        return saveOwnAccount()

    @app.post("/api/account/password")
    def saveOwnPassword():
        return saveOwnAccount(passwordChange=True)

    @app.get("/api/account/sessions")
    def ownSessions():
        with authenticationLock:
            if sessions.get(sessionKey(request.cookies.get("npfSession"))) is not g.browserSession:
                return jsonify({"error": "Sign In required"}), 401
            active = [dict(value, current=(key == sessionKey(request.cookies.get("npfSession")))) for key, value in sessions.items()
                if value.get("userId") == g.user["id"] and value.get("authVersion") == g.user["authVersion"] and value["expiresAt"] > time.time()]
        labels = dict(getDatabase().execute("SELECT installationId, label FROM deviceLabels WHERE userId = ?", (g.user["id"],)).fetchall())
        fields = ("id", "client", "lastIp", "signedInAt", "lastActiveAt", "current")
        return jsonify([{**{field: value[field] for field in fields}, "label": labels.get(value.get("installationId"), "")}
                        for value in sorted(active, key=lambda value: (not value["current"], -value["signedInAt"], value["id"]))])

    @app.post("/api/account/sessions/label")
    def renameOwnSessionDevice():
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict) or set(submitted) != {"id", "label"} or not isinstance(submitted["id"], str):
            raise ValidationError("Submit a session and device label")
        label = validateDeviceLabel(submitted["label"])
        currentToken = sessionKey(request.cookies.get("npfSession"))
        userId, authVersion = g.user["id"], g.user["authVersion"]
        with authenticationLock:
            if sessions.get(currentToken) is not g.browserSession:
                return jsonify({"error": "Sign In required"}), 401
            now = time.time()
            target = next(((key, value) for key, value in sessions.items() if value.get("id") == submitted["id"]
                           and value.get("userId") == userId and value.get("authVersion") == authVersion
                           and value["expiresAt"] > now and value.get("installationId")), None)
            if target is None:
                raise ValidationError("Session is no longer available")
            targetToken, value = target
            connection = getDatabase()
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                if persistentLogins:
                    storedTokens = {row[0] for row in connection.execute("""SELECT tokenDigest FROM browserSessions
                        WHERE tokenDigest IN (?, ?) AND userId = ? AND authVersion = ? AND expiresAt > ?""",
                        (currentToken, targetToken, userId, authVersion, time.time()))}
                    if currentToken not in storedTokens:
                        return jsonify({"error": "Sign In required"}), 401
                    if targetToken not in storedTokens:
                        raise ValidationError("Session is no longer available")
                saveDeviceLabel(connection, userId, value["installationId"], label)
        return jsonify({"status": "ok"})

    @app.post("/api/account/sessions/logout")
    def revokeOwnSessions():
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict) or not ((set(submitted) == {"others"} and submitted["others"] is True) or (set(submitted) == {"id"} and isinstance(submitted["id"], str))):
            raise ValidationError("Choose a session or Log out other sessions")
        currentToken = sessionKey(request.cookies.get("npfSession"))
        with authenticationLock:
            if sessions.get(currentToken) is not g.browserSession:
                return jsonify({"error": "Sign In required"}), 401
            matching = [key for key, value in sessions.items() if value.get("userId") == g.user["id"]
                and (key != currentToken if submitted.get("others") else value.get("id") == submitted["id"])]
            if "id" in submitted and not matching:
                raise ValidationError("Session is no longer available")
            from push import removeInstallations
            connection = getDatabase()
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                removeInstallations(connection, g.user["id"], [sessions[key].get("installationId") for key in matching])
                if persistentLogins:
                    connection.executemany("DELETE FROM browserSessions WHERE tokenDigest = ? AND userId = ?", [(key, g.user["id"]) for key in matching])
            for key in matching:
                del sessions[key]
        loggedOut = currentToken in matching
        response = jsonify({"status": "ok", "loggedOut": loggedOut})
        if loggedOut:
            response.delete_cookie("npfSession", secure=request.is_secure, httponly=True, samesite="Lax")
        return response

    @app.get("/api/account/notifications")
    def ownNotificationDevices():
        with authenticationLock:
            if sessions.get(sessionKey(request.cookies.get("npfSession"))) is not g.browserSession:
                return jsonify({"error": "Sign In required"}), 401
            now = time.time()
            signedInInstallations = {value.get("installationId") for value in sessions.values()
                if value.get("userId") == g.user["id"] and value.get("authVersion") == g.user["authVersion"] and value["expiresAt"] > now}
        devices = []
        for row in getDatabase().execute("""SELECT p.id, p.client, p.installationId, p.subscription, l.name AS ledgerName, d.label
            FROM pushSubscriptions p JOIN ledgers l ON l.id = p.ledgerId
            LEFT JOIN deviceLabels d ON d.userId = p.userId AND d.installationId = p.installationId
            WHERE p.userId = ?""", (g.user["id"],)):
            label = (row["label"] or "") if row["installationId"] else json.loads(row["subscription"]).get("deviceLabel", "")
            devices.append({"id": row["id"], "client": row["client"], "ledgerName": row["ledgerName"], "label": label,
                "current": bool(row["installationId"] and row["installationId"] == g.browserSession.get("installationId")),
                "sessionStatus": "unknown" if not row["installationId"] else "signed-in" if row["installationId"] in signedInInstallations else "no-active-session"})
        return jsonify(sorted(devices, key=lambda device: (not device["current"], (device["label"] or device["client"]).casefold(), device["ledgerName"].casefold(), device["id"])))

    @app.post("/api/account/notifications/label")
    def renameOwnNotificationDevice():
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict) or set(submitted) != {"id", "label"} or type(submitted["id"]) is not int or submitted["id"] <= 0:
            raise ValidationError("Submit a notification enrollment and device label")
        from push import renameNotificationDevice
        renameNotificationDevice(getDatabase(), g.user["id"], submitted["id"], submitted["label"])
        return jsonify({"status": "ok"})

    @app.post("/api/account/notifications/disable")
    def disableOwnNotifications():
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict) or not ((set(submitted) == {"all"} and submitted["all"] is True) or (set(submitted) == {"currentDevice"} and submitted["currentDevice"] is True) or (set(submitted) == {"id"} and type(submitted["id"]) is int and submitted["id"] > 0)):
            raise ValidationError("Choose a notification enrollment or Disable all notifications")
        connection = getDatabase()
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            if submitted.get("all"):
                connection.execute("DELETE FROM pushSubscriptions WHERE userId = ?", (g.user["id"],))
            elif submitted.get("currentDevice"):
                from push import removeInstallations
                removeInstallations(connection, g.user["id"], [g.browserSession.get("installationId")])
            elif not connection.execute("DELETE FROM pushSubscriptions WHERE userId = ? AND id = ?", (g.user["id"], submitted["id"])).rowcount:
                raise ValidationError("Notification enrollment is no longer available")
        return jsonify({"status": "ok"})

    @app.route("/api/ledgers", methods=["GET", "POST"])
    def ledgers():
        if request.method == "GET":
            return jsonify(g.accessibleLedgers)
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict) or set(submitted) != {"name"}:
            raise ValidationError("Submit the ledger name")
        ledgerId = createPersonalLedger(getDatabase(), g.user["id"], submitted["name"])
        return jsonify({"id": ledgerId}), 201

    @app.get("/api/sharing")
    def sharingDetails():
        connection = getDatabase()
        owner = g.user["role"] == "owner"
        sharing = {
            "members": sharingAccessList(connection, includeOwnershipEligibility=owner), "invitations": [],
            "ledgerPreferences": ledgerPreferences(connection),
            "currencyOptions": {code: label for code, (label, _) in ledgerCurrencyOptions.items()},
            "localeOptions": {code: details[0] for code, details in ledgerLocaleOptions.items()},
        }
        if owner:
            sharing["invitations"] = [dict(row) for row in connection.execute("""SELECT i.id, u.username, i.role, i.expiresAt FROM sharingInvitations i
                JOIN users u ON u.id = i.recipientUserId WHERE i.ledgerId = currentLedgerId() AND i.status = 'Pending' AND i.expiresAt > ? ORDER BY i.id""", (int(time.time()),))]
            sharing["ownershipTransfer"] = sentOwnershipTransfer(connection)
        return jsonify(sharing)

    @app.patch("/api/sharing/<int:userId>")
    def sharingMember(userId):
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict) or (set(submitted) != {"role"} and submitted != {"revoke": True}):
            raise ValidationError("Submit a role or revoke access")
        changeSharingAccess(getDatabase(), userId, submitted.get("role"), submitted.get("revoke", False))
        return jsonify({"status": "ok"})

    @app.route("/api/invitations", methods=["GET", "POST"])
    def invitations():
        if request.method == "GET":
            return jsonify(recipientInvitations(getDatabase(), g.user["id"]))
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict):
            raise ValidationError("Submit Username and role")
        invitationId = sendSharingInvitation(getDatabase(), submitted.get("username"), submitted.get("role"))
        g.pushInvitationId = invitationId
        return jsonify({"id": invitationId}), 201

    @app.post("/api/invitations/<int:invitationId>/decision")
    def invitationDecision(invitationId):
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict) or submitted.get("decision") not in {"accept", "decline"}:
            raise ValidationError("Choose Accept or Decline")
        ledgerId = decideSharingInvitation(getDatabase(), invitationId, g.user["id"], submitted["decision"])
        return jsonify({"ledgerId": ledgerId})

    @app.post("/api/invitations/<int:invitationId>/cancel")
    def cancelInvitation(invitationId):
        decideSharingInvitation(getDatabase(), invitationId, g.user["id"], "cancel")
        return jsonify({"status": "ok"})

    @app.post("/api/sharing/ownership-transfer")
    def offerOwnershipTransfer():
        submitted = jsonObject()
        if set(submitted) != {"recipientUserId", "currentPassword"}:
            raise ValidationError("Choose a Member and confirm your current password")
        with authenticationLock:
            if sessions.get(sessionKey(request.cookies.get("npfSession"))) is not g.browserSession:
                return jsonify({"error": "Sign In required"}), 401
            username = g.user["usernameKey"]
            now = time.time()
            failures, until = usernameAttempts.get(username, (0, now + 300))
            if now >= until:
                failures, until = 0, now + 300
            if failures >= 5:
                response = jsonify({"error": "Too many password attempts. Try again later."})
                response.headers["Retry-After"] = str(max(1, int(until - now)))
                return response, 429
            try:
                transferId = startOwnershipTransfer(
                    getDatabase(), submitted["recipientUserId"], submitted["currentPassword"], g.browserSession["authVersion"],
                )
            except ValidationError as error:
                if getattr(error, "code", None) == "incorrect_current_password":
                    failures += 1
                    usernameAttempts[username] = (failures, now + 300 if failures == 5 else until)
                raise
            usernameAttempts.pop(username, None)
        return jsonify({"id": transferId}), 201

    @app.post("/api/sharing/ownership-transfer/<int:transferId>/cancel")
    def cancelOwnershipTransfer(transferId):
        with authenticationLock:
            if sessions.get(sessionKey(request.cookies.get("npfSession"))) is not g.browserSession:
                return jsonify({"error": "Sign In required"}), 401
            decideOwnershipTransfer(getDatabase(), transferId, g.user["id"], "cancel",
                                    expectedAuthVersion=g.browserSession["authVersion"])
        return jsonify({"status": "ok"})

    @app.get("/api/ownership-transfers")
    def ownershipTransfers():
        return jsonify(receivedOwnershipTransfers(getDatabase(), g.user["id"]))

    @app.post("/api/ownership-transfers/<int:transferId>/decision")
    def ownershipTransferDecision(transferId):
        submitted = jsonObject()
        if set(submitted) != {"decision"} or submitted["decision"] not in ("accept", "decline"):
            raise ValidationError("Choose Accept or Decline")
        with authenticationLock:
            if sessions.get(sessionKey(request.cookies.get("npfSession"))) is not g.browserSession:
                return jsonify({"error": "Sign In required"}), 401
            ledgerId = decideOwnershipTransfer(getDatabase(), transferId, g.user["id"], submitted["decision"],
                                               expectedAuthVersion=g.browserSession["authVersion"])
        return jsonify({"ledgerId": ledgerId})

    @app.route("/api/ledger", methods=["GET", "PUT"])
    def saveLedgerName():
        connection = getDatabase()
        if request.method == "PUT":
            submitted = request.get_json(silent=True)
            if not isinstance(submitted, dict):
                raise ValidationError("Submit the ledger name")
            renameLedger(connection, submitted.get("name"))
        return dict(connection.execute("SELECT id, name FROM ledgers WHERE id = currentLedgerId()").fetchone())

    @app.put("/api/ledger/preferences")
    def updateLedgerPreferences():
        return jsonify(saveLedgerPreferences(getDatabase(), jsonObject()))

    @app.after_request
    def disallowIndexing(response):
        if response.mimetype == "text/html":
            response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        if response.mimetype == "text/html" or request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        return response

    @app.route("/robots.txt", methods=["GET", "HEAD"])
    def robots():
        return Response("User-agent: *\nDisallow: /\n", content_type="text/plain; charset=utf-8")

    def jsonObject():
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict):
            raise ValidationError("Request body must be a JSON object")
        return submitted

    def getDatabase():
        if "database" not in g:
            g.database = connectDatabase(app.config["DATABASE_PATH"], dailyBackups=True)
            g.database.configuration = configuration
            g.database.operationalLogs = operationalLogs
        return g.database

    @app.teardown_appcontext
    def closeDatabase(exception=None):
        connection = g.pop("database", None)
        if connection is not None:
            connection.close()

    @app.errorhandler(ValidationError)
    def validationFailure(error):
        if isinstance(error, (InvitationRateLimit, IdentityRateLimit)):
            response = jsonify({"error": str(error)})
            response.headers["Retry-After"] = str(error.retryAfter)
            return response, 429
        response = {"error": str(error)}
        if not request.path.startswith("/api/integration/"):
            for key in ("field", "code", "rows", "rowId"):
                if (value := getattr(error, key, None)) is not None:
                    response[key] = value
        return jsonify(response), 409 if isinstance(error, SubmissionConflict) else 400

    @app.errorhandler(RequestEntityTooLarge)
    def oversizedSubmission(error):
        if request.endpoint in {"integrationSubmissions", "updateIntegrationPending"} and request.method in {"POST", "PUT"}:
            return jsonify({"error": "Request exceeds the 1 MiB limit"}), 413
        return error

    @app.errorhandler(Exception)
    def unexpectedFailure(error):
        if isinstance(error, HTTPException):
            return error
        operationalLogs.write("startup", "An application request failed. No successful save was reported. Check the server terminal for diagnostic details before retrying.")
        app.logger.exception("Unexpected request failure")
        return jsonify({"error": "Unexpected application error"}), 500

    @app.route("/")
    @app.route("/transactions")
    @app.route("/new-transaction")
    @app.route("/new-transfer")
    @app.route("/settings")
    @app.route("/budget")
    @app.route("/simulator")
    @app.route("/pending")
    def pageShell():
        return render_template_string((projectDirectory / "index.html").read_text(), mode=None, version=applicationVersion)

    @app.route("/styles.css")
    def styles():
        stylesheetPath = projectDirectory / "styles.css"
        stylesheet = stylesheetPath.read_bytes() + b"\n" + printStylesPath.read_bytes()
        return send_file(
            BytesIO(stylesheet), download_name="styles.css", etag=hashlib.sha256(stylesheet).hexdigest(),
            last_modified=max(stylesheetPath.stat().st_mtime, printStylesPath.stat().st_mtime),
        )

    @app.route("/pwa.webmanifest", methods=["GET", "HEAD"])
    def webAppManifest():
        return send_from_directory(projectDirectory, "pwa.webmanifest", mimetype="application/manifest+json")

    @app.get("/pwa-policy")
    def pwaPolicy():
        response = jsonify({key: configuration[key] for key in ("pwaOfflineEnabled", "pushNotificationsEnabled")})
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/offline-shell")
    def offlineShell():
        # A public empty shell contains no authenticated data; snapshots stay local.
        if not configuration["pwaOfflineEnabled"]:
            return Response("Offline access is disabled by the administrator.", status=404)
        return pageShell()

    @app.get("/offline.js")
    def offlineJavascript():
        return send_from_directory(projectDirectory, "offline.js", mimetype="text/javascript")

    @app.get("/service-worker.js")
    def serviceWorker():
        response = Response((projectDirectory / "service-worker.js").read_text().replace("__APPLICATION_VERSION__", applicationVersion).replace("__PWA_OFFLINE_ENABLED__", str(configuration["pwaOfflineEnabled"]).lower()).replace("__PUSH_NOTIFICATIONS_ENABLED__", str(configuration["pushNotificationsEnabled"]).lower()), mimetype="text/javascript")
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.route("/theme.js", methods=["GET", "HEAD"])
    def themeJavascript():
        return send_from_directory(projectDirectory, "theme.js", mimetype="text/javascript")

    @app.route("/assets/<path:filename>", methods=["GET", "HEAD"])
    def pwaIcon(filename):
        if filename not in {"icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png"}:
            return Response(status=404)
        return send_from_directory(projectDirectory / "assets", filename, mimetype="image/png")

    @app.route("/authentication.js")
    def authenticationJavascript():
        return send_from_directory(projectDirectory, "authentication.js")

    @app.route("/app.js")
    def javascript():
        return send_from_directory(projectDirectory, "app.js")

    @app.get("/api/backup")
    def downloadBackup():
        with tempfile.TemporaryDirectory(prefix="npf-web-backup-") as temporaryDirectory:
            backupPath = Path(temporaryDirectory) / "finance-backup.db"
            validateDownloadOptions()
            exportLedgerDatabase(getDatabase(), backupPath)
            backupBytes = backupPath.read_bytes()
        return send_file(
            BytesIO(backupBytes),
            mimetype="application/vnd.sqlite3",
            as_attachment=True,
            download_name=f"finance-backup-{date.today().isoformat()}.db",
        )

    @app.get("/api/package")
    def downloadApplicationPackage():
        return packageDownloadResponse(True)

    @app.get("/api/package-no-db")
    def downloadApplicationPackageWithoutDatabase():
        return packageDownloadResponse(False)

    def validateDownloadOptions():
        if set(request.args) - {"ledger"}:
            raise ValidationError("Unsupported download option")

    def packageDownloadResponse(includeDatabase):
        try:
            # Web exports never persist whole-installation snapshots in packages/.
            with tempfile.TemporaryDirectory(prefix="npf-web-package-") as directory:
                exportedPath = Path(directory) / "finance.db"
                if includeDatabase:
                    validateDownloadOptions()
                    exportLedgerDatabase(getDatabase(), exportedPath)
                result = createApplicationPackage(
                    repositoryPath=projectDirectory,
                    databasePath=exportedPath,
                    outputPath=Path(directory) / "packages",
                    includeDatabase=includeDatabase,
                    includeServerFiles=False,
                )
                archiveBytes = result["archivePath"].read_bytes()
                archiveName = result["archivePath"].name
        except PackagingError as error:
            app.logger.error("Application package creation failed: %s", error)
            return jsonify({"error": str(error)}), 500
        response = send_file(BytesIO(archiveBytes), mimetype="application/zip", as_attachment=True, download_name=archiveName)
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response

    @app.route("/health")
    def health():
        connection = connectDatabase(app.config["DATABASE_PATH"])
        try:
            connection.execute("SELECT 1").fetchone()
        finally:
            connection.close()
        return {"status": "ok", "schemaVersion": schemaVersion, "applicationVersion": applicationVersion}

    @app.get("/api/application")
    def applicationDetails():
        return {"name": "No Part Finance", "version": applicationVersion}

    @app.post("/api/money/evaluate")
    def evaluateMoneyExpression():
        expression = jsonObject().get("expression")
        amountCents = parseMoneyCents(expression)
        absoluteCents = abs(amountCents)
        inputValue = f"{absoluteCents // 100:,}.{absoluteCents % 100:02d}"
        if amountCents < 0:
            inputValue = "-" + inputValue
        displayValue = formatLedgerMoney(amountCents, ledgerPreferences(getDatabase()))
        return {"amountCents": amountCents, "inputValue": inputValue, "displayValue": displayValue}

    @app.get("/api/accounts")
    def listAccounts():
        connection = getDatabase()
        rows = accountBalances(connection)
        selectorOrder = {row["id"]: index for index, row in enumerate(sorted(rows, key=lambda account: (account["name"].lower(), account["id"])))}
        return jsonify([{**dict(row), "pinnedForSelection": bool(row["pinnedForSelection"]), "selectorOrder": selectorOrder[row["id"]], "defaultTransferDescription": defaultTransferDescription(row)} for row in rows])

    def transactionEventRows(connection):
        return connection.execute(
            """
            SELECT t.*, a.name AS accountName, a.accountClass, a.active AS accountActive,
                   c.name AS categoryName, c.reportingRole AS categoryRole, c.active AS categoryActive,
                   EXISTS(SELECT 1 FROM scopedcategories child WHERE child.parentCategoryId = c.id) AS hasChildren
            FROM scopedtransactions AS t
            JOIN scopedaccounts AS a ON a.id = t.accountId
            LEFT JOIN scopedcategories AS c ON c.id = t.categoryId
            ORDER BY t.date DESC, t.id DESC
            """
        ).fetchall()

    def addSimulatorEligibility(events, rows):
        rowsById = {row["id"]: row for row in rows}
        transferRows = {}
        for row in rows:
            if row["transferId"]:
                transferRows.setdefault(row["transferId"], []).append(row)
        for event in events:
            try:
                if event["transferId"]:
                    simulatorTransferMapping(transferRows[event["transferId"]])
                else:
                    simulatorTransactionMapping(rowsById[event["id"]])
                event["simulatorEligible"] = True
            except ValidationError:
                event["simulatorEligible"] = False
            for field in ("accountActive", "categoryActive", "hasChildren"):
                event.pop(field, None)

    @app.get("/api/dashboard")
    def getDashboard():
        connection = getDatabase()
        period = request.args.get("period", "thisMonth")
        preferences = ledgerPreferences(connection)
        today = date.today()
        report = dashboardReport(
            connection, period, request.args.get("startDate"), request.args.get("endDate"), today=today
        )
        with connection:
            connection.execute("BEGIN")
            accountRows = [
                row for row in accountBalances(connection, activeOnly=True)
                if row["accountClass"] in ("cash", "credit")
            ]
            if connection.actorKind != "integration" and (
                request.args.get("includeSavingsGoals") == "true" or request.endpoint == "browserPrintReport"
            ):
                report["savingsGoals"] = savingsGoalsSummary(connection, accounts=accountRows, today=today)
        report["totalCreditBalanceCents"] = -sum(
            row["balanceCents"] for row in accountRows if row["accountClass"] == "credit"
        )
        eligibleCards = [row for row in accountRows if row["accountClass"] == "credit" and row["accountSubtype"] == "Credit Card" and row["creditLimitCents"]]
        report["totalCreditLimitCents"] = sum(row["creditLimitCents"] for row in eligibleCards)
        report["totalRevolvingOwedCents"] = sum(max(0, -row["balanceCents"]) for row in eligibleCards)
        report["totalUtilization"] = utilizationStatus(
            report["totalRevolvingOwedCents"], report["totalCreditLimitCents"], "Total revolving utilization", preferences
        )
        eventRows = transactionEventRows(connection)
        report["currentDate"] = today.isoformat()
        report["accounts"] = [dict(row) for row in accountRows]
        for account in report["accounts"]:
            account.update(accountEligibility(account))
            account["utilization"] = (
                utilizationStatus(max(0, -account["balanceCents"]), account["creditLimitCents"], f"{account['name']} utilization", preferences)
                if account["accountClass"] == "credit" and account["accountSubtype"] == "Credit Card"
                else None
            )
            account["minimumStatus"] = minimumStatus(
                account["minimumBalanceCents"], account["minimumCautionPercent"], account["balanceCents"], preferences
            )
        report["minimumBalanceAlerts"] = [
            {"accountName": account["name"], **account["minimumStatus"]}
            for account in report["accounts"] if account["minimumStatus"] and account["minimumStatus"]["state"] == "red"
        ]
        report["creditUtilizationAlerts"] = []
        for account in report["accounts"]:
            limit = account["creditLimitCents"]
            warning = account["utilizationWarningBasisPoints"]
            owed = max(0, -account["balanceCents"])
            if (account["accountClass"] == "credit" and account["accountSubtype"] == "Credit Card"
                    and limit and warning and owed > 0 and owed * 10000 >= limit * warning):
                displayedBasisPoints = (owed * 10000 + limit // 2) // limit
                warningLabel = formatLedgerNumber(warning, preferences, grouped=False).rstrip("0").rstrip(".,")
                report["creditUtilizationAlerts"].append({
                    "accountName": account["name"], "balanceCents": owed,
                    "utilizationLabel": f"{formatLedgerNumber(displayedBasisPoints, preferences, grouped=False)}%",
                    "warningLabel": f"{warningLabel}%",
                })
        recentRows, pinnedRows = [], []
        for row in eventRows:
            group = pinnedRows if row["pinned"] and row["transferId"] is None else recentRows
            group.append(row)
        report["recentTransactions"] = combinedRecentEvents(recentRows)
        report["quickUpdates"] = combinedRecentEvents(pinnedRows, limit=len(pinnedRows))
        addSimulatorEligibility(report["recentTransactions"] + report["quickUpdates"], eventRows)
        return jsonify(report)

    @app.get("/api/report-periods")
    def reportPeriods():
        today = date.today()
        currentMonth = today.replace(day=1)
        previousMonth = addCalendarMonths(currentMonth, -1).isoformat()
        oldestMonth = addCalendarMonths(currentMonth, -11).isoformat() if request.args.get("view") == "dashboard" else ""
        connection = getDatabase()
        monthRows = connection.execute(
            """
            SELECT DISTINCT substr(date, 1, 7) AS month
            FROM scopedtransactions
            WHERE date >= ? AND date < ?
            ORDER BY month DESC
            """,
            (oldestMonth, previousMonth),
        ).fetchall()
        months = [row["month"] for row in monthRows]
        if request.args.get("includeMetadata") == "true":
            return jsonify({
                "months": months, "currentDate": today.isoformat(),
                "lastYearAvailable": lastYearHasTransactions(connection, today),
            })
        return jsonify(months)

    @app.post("/api/accounts")
    def addAccount():
        accountRequest = jsonObject()
        accountId = createAccount(
            getDatabase(), accountRequest.get("name"), accountRequest.get("accountClass"),
            accountRequest.get("accountSubtype"), accountRequest.get("displayOrder", 0),
            accountRequest.get("openingBalance"),
            accountRequest.get("creditLimit"),
            accountRequest.get("minimumBalance"), accountRequest.get("minimumCautionPercent"),
            accountRequest.get("utilizationWarning"), accountRequest.get("pinnedForSelection", False),
        )
        return jsonify({"id": accountId}), 201

    @app.patch("/api/accounts/<int:accountId>")
    def editAccount(accountId):
        accountRequest = jsonObject()
        existingAccount = getDatabase().execute(
            "SELECT displayOrder, pinnedForSelection FROM scopedaccounts WHERE id = ?", (accountId,)
        ).fetchone()
        if not existingAccount:
            raise ValidationError("Account was not found")
        updateAccount(
            getDatabase(), accountId, accountRequest.get("name"),
            accountRequest.get("accountClass"), accountRequest.get("accountSubtype"),
            existingAccount["displayOrder"], accountRequest.get("active", True),
            accountRequest.get("creditLimit"),
            accountRequest.get("minimumBalance"), accountRequest.get("minimumCautionPercent"),
            accountRequest.get("utilizationWarning"), accountRequest.get("pinnedForSelection", bool(existingAccount["pinnedForSelection"])),
        )
        return jsonify({"status": "ok"})

    @app.post("/api/accounts/minimum-helper")
    def accountMinimumHelper():
        accountRequest = jsonObject()
        from database import cashMinimumValues
        minimumBalanceCents, cautionPercent = cashMinimumValues(
            "cash", accountRequest.get("minimumBalance"), accountRequest.get("minimumCautionPercent")
        )
        if minimumBalanceCents is None:
            return jsonify({"minimumBalanceCents": None, "minimumCautionPercent": None, "lines": []})
        preferences = ledgerPreferences(getDatabase())
        status = minimumStatus(minimumBalanceCents, cautionPercent, minimumBalanceCents, preferences)
        green = status["greenThresholdCents"]
        if cautionPercent == 0:
            lines = [f"Green: {formatLedgerMoney(green, preferences)} and above", "Exact minimum: At minimum", f"Red: {formatLedgerMoney(minimumBalanceCents - 1, preferences)} and below"]
        else:
            lines = [f"Green: {formatLedgerMoney(green, preferences)} and above", f"Yellow: {formatLedgerMoney(minimumBalanceCents, preferences)} through {formatLedgerMoney(green - 1, preferences)}", f"Red: {formatLedgerMoney(minimumBalanceCents - 1, preferences)} and below"]
        return jsonify({"minimumBalanceCents": minimumBalanceCents, "minimumCautionPercent": cautionPercent, "lines": lines})

    @app.post("/api/accounts/utilization-warning-helper")
    def accountUtilizationWarningHelper():
        accountRequest = jsonObject()
        warningBalanceCents = utilizationWarningHelper(
            accountRequest.get("creditLimit"), accountRequest.get("utilizationWarning")
        )
        return jsonify({
            "warningBalanceCents": warningBalanceCents,
            "text": "" if warningBalanceCents is None else
                f"Warning begins at a {formatLedgerMoney(warningBalanceCents, ledgerPreferences(getDatabase()))} balance.",
        })

    @app.post("/api/accounts/<int:accountId>/reconciliation")
    def reconcileBalance(accountId):
        reconciliationRequest = jsonObject()
        balanceOffsetCents, differenceCents = reconcileAccountBalance(
            getDatabase(), accountId, reconciliationRequest.get("actualBalance"),
        )
        return jsonify({
            "balanceOffsetCents": balanceOffsetCents,
            "differenceCents": differenceCents,
            "balanceCents": getDatabase().execute(
                "SELECT balanceOffsetCents + COALESCE((SELECT SUM(amountCents) FROM scopedtransactions WHERE accountId = scopedaccounts.id), 0) FROM scopedaccounts WHERE id = ?",
                (accountId,),
            ).fetchone()[0],
        })

    @app.get("/api/categories")
    def listCategories():
        rows = getDatabase().execute(
            """
            SELECT c.*, EXISTS(
                SELECT 1 FROM scopedcategories AS child WHERE child.parentCategoryId = c.id
            ) AS hasChildren
            FROM scopedcategories AS c
            ORDER BY c.displayOrder, c.name
            """
        ).fetchall()
        return jsonify([dict(row) for row in rows])

    @app.post("/api/categories")
    def addCategory():
        categoryRequest = jsonObject()
        categoryId = createCategory(
            getDatabase(), categoryRequest.get("name"), categoryRequest.get("parentCategoryId"),
            categoryRequest.get("displayOrder", 0),
            categoryRequest.get("offerReimbursement", False),
            categoryRequest.get("reportingRole", "expense"),
        )
        return jsonify({"id": categoryId}), 201

    @app.patch("/api/categories/<int:categoryId>")
    def editCategory(categoryId):
        categoryRequest = jsonObject()
        updateCategory(
            getDatabase(), categoryId, categoryRequest.get("name"),
            categoryRequest.get("parentCategoryId"), categoryRequest.get("displayOrder", 0),
            categoryRequest.get("active", True),
            categoryRequest.get("offerReimbursement", False),
            categoryRequest.get("reportingRole", "expense"),
        )
        return jsonify({"status": "ok"})

    @app.delete("/api/categories/<int:categoryId>")
    def removeCategory(categoryId):
        deleteCategory(getDatabase(), categoryId)
        return jsonify({"status": "ok"})

    @app.get("/api/settings")
    def listSettings():
        connection = getDatabase()
        rows = connection.execute("SELECT key, value FROM scopedapplicationSettings").fetchall()
        settings = {row["key"]: row["value"] for row in rows}
        preferences = ledgerPreferences(connection)
        for key in ("displayCurrency", "locale", "fiscalYearStartMonth"):
            settings[key] = str(preferences[key])
        settings.setdefault("integrationTransferDefaultDescription", "0")
        settings.setdefault("monthlySuggestionWindowDays", "3")
        settings.setdefault("quarterlySuggestionWindowMonths", "1")
        settings.setdefault("annualSuggestionWindowMonths", "3")
        return jsonify(settings)

    @app.put("/api/settings/integration-transfers")
    def saveIntegrationTransferSettings():
        settingsRequest = request.get_json(silent=True)
        if not isinstance(settingsRequest, dict) or set(settingsRequest) != {"useDefaultDescription"} or type(settingsRequest["useDefaultDescription"]) is not bool:
            raise ValidationError("Submit useDefaultDescription as a Boolean")
        connection = getDatabase()
        with connection:
            connection.execute("INSERT INTO applicationSettings (key, value) VALUES ('integrationTransferDefaultDescription', ?) ON CONFLICT(ledgerId, key) DO UPDATE SET value = excluded.value", ("1" if settingsRequest["useDefaultDescription"] else "0",))
        return jsonify({"useDefaultDescription": settingsRequest["useDefaultDescription"]})

    @app.get("/api/simulator")
    def getSimulator(repairMissingLinks=None):
        rawPlanId = request.args.get("plan")
        try:
            planId = int(rawPlanId) if rawPlanId else None
        except ValueError:
            planId = None
        if repairMissingLinks is None:
            repairMissingLinks = bool(g.user and g.user["role"] in {"owner", "member"})
        return jsonify(simulatorWorkspace(getDatabase(), planId, repairMissingLinks=repairMissingLinks))

    @app.get("/api/simulator/send-preview")
    def simulatorSendPreview():
        transactionId = request.args.get("transactionId")
        transferId = request.args.get("transferId")
        try:
            transactionId = int(transactionId) if transactionId else None
        except ValueError as error:
            raise ValidationError("Transaction does not exist") from error
        mapping = simulatorLedgerMapping(getDatabase(), transactionId, transferId)
        plans = getDatabase().execute(
            "SELECT id, name, planDate FROM scopedsimulatorPlans ORDER BY planDate, id"
        ).fetchall()
        return jsonify({"preview": mapping, "plans": [dict(plan) for plan in plans]})

    @app.post("/api/simulator/send")
    def sendTransactionToSimulator():
        sendRequest = jsonObject()
        try:
            planId = int(sendRequest.get("planId"))
            transactionId = int(sendRequest["transactionId"]) if sendRequest.get("transactionId") else None
        except (TypeError, ValueError) as error:
            raise ValidationError("Simulator plan is required") from error
        rowId, planName = sendLedgerEventToSimulator(
            getDatabase(), planId, transactionId, sendRequest.get("transferId") or None
        )
        return jsonify({"id": rowId, "planName": planName}), 201

    @app.post("/api/simulator/plans")
    def addSimulatorPlan():
        planRequest = jsonObject()
        duplicatePlanId = planRequest.get("duplicatePlanId")
        if duplicatePlanId not in (None, ""):
            try:
                duplicatePlanId = int(duplicatePlanId)
            except (TypeError, ValueError) as error:
                raise ValidationError("Source plan does not exist") from error
        planId = createSimulatorPlan(getDatabase(), planRequest.get("name"), planRequest.get("planDate"), duplicatePlanId)
        return jsonify({"id": planId}), 201

    @app.patch("/api/simulator/plans/<int:planId>")
    def editSimulatorPlan(planId):
        planRequest = jsonObject()
        updateSimulatorPlan(getDatabase(), planId, planRequest.get("name"), planRequest.get("planDate"))
        return jsonify({"status": "ok"})

    @app.delete("/api/simulator/plans/<int:planId>")
    def removeSimulatorPlan(planId):
        deleteSimulatorPlan(getDatabase(), planId)
        return jsonify({"status": "ok"})

    @app.post("/api/simulator/plans/<int:planId>/rows")
    def addSimulatorRow(planId):
        rowRequest = jsonObject()
        rowId = saveSimulatorRow(getDatabase(), planId, None, rowRequest.get("rowType"),
            rowRequest.get("fromAccountId"), rowRequest.get("toAccountId"), rowRequest.get("categoryId"),
            rowRequest.get("label"), rowRequest.get("amount"))
        return jsonify({"id": rowId}), 201

    @app.patch("/api/simulator/plans/<int:planId>/rows/<int:rowId>")
    def editSimulatorRow(planId, rowId):
        rowRequest = jsonObject()
        saveSimulatorRow(getDatabase(), planId, rowId, rowRequest.get("rowType"),
            rowRequest.get("fromAccountId"), rowRequest.get("toAccountId"), rowRequest.get("categoryId"),
            rowRequest.get("label"), rowRequest.get("amount"))
        return jsonify({"status": "ok"})

    @app.delete("/api/simulator/plans/<int:planId>/rows/<int:rowId>")
    def removeSimulatorRow(planId, rowId):
        deleteSimulatorRow(getDatabase(), planId, rowId)
        return jsonify({"status": "ok"})

    @app.delete("/api/simulator/plans/<int:planId>/executed-rows")
    def removeExecutedSimulatorRows(planId):
        cleanupRequest = jsonObject()
        planName, deletedCount = deleteExecutedSimulatorRows(
            getDatabase(), planId, cleanupRequest.get("expectedCount")
        )
        return jsonify({"status": "ok", "planName": planName, "deletedCount": deletedCount})

    @app.patch("/api/simulator/plans/<int:planId>/rows/<int:rowId>/execution")
    def editSimulatorExecution(planId, rowId):
        executionRequest = jsonObject()
        setSimulatorRowExecuted(getDatabase(), planId, rowId, bool(executionRequest.get("executed")))
        return jsonify({"status": "ok"})

    @app.post("/api/simulator/plans/<int:planId>/rows/<int:rowId>/transaction")
    def recordSimulatorOrdinaryTransaction(planId, rowId):
        transactionRequest = jsonObject()
        transactionId = recordSimulatorTransaction(
            getDatabase(), planId, rowId, transactionRequest.get("accountId"),
            transactionRequest.get("date"), transactionRequest.get("description"),
            transactionRequest.get("categoryId"), transactionRequest.get("amount"),
            transactionRequest.get("pinned", False),
        )
        return jsonify({"id": transactionId}), 201

    @app.post("/api/simulator/plans/<int:planId>/rows/<int:rowId>/transfer")
    def recordSimulatorPaymentOrTransfer(planId, rowId):
        transferRequest = jsonObject()
        transferId, transactionId = recordSimulatorTransfer(
            getDatabase(), planId, rowId, transferRequest.get("date"),
            transferRequest.get("fromAccountId"), transferRequest.get("toAccountId"),
            transferRequest.get("amount"), transferRequest.get("description", "Transfer"),
        )
        return jsonify({"transferId": transferId, "transactionId": transactionId}), 201

    @app.get("/api/audit-log")
    def auditLog():
        if set(request.args) - {"page", "perPage"} or any(len(request.args.getlist(key)) != 1 for key in request.args):
            raise ValidationError("Use only page and perPage for the Audit log")
        return jsonify(auditLogPage(getDatabase(), request.args.get("page", "1"), request.args.get("perPage", "50")))

    @app.get("/api/system/database-status")
    def databaseStatus():
        connection = getDatabase()
        transactionCount = connection.execute("SELECT COUNT(*) FROM scopedtransactions").fetchone()[0]
        accountCount = connection.execute("SELECT COUNT(*) FROM scopedaccounts").fetchone()[0]
        databaseSchemaVersion = connection.execute("PRAGMA user_version").fetchone()[0]
        latestChange = connection.execute("SELECT MAX(changedAt) FROM auditEvents WHERE ledgerId = currentLedgerId()").fetchone()[0]
        modifiedTime = localTimestamp(latestChange)
        return jsonify({
            "transactionCount": transactionCount,
            "accountCount": accountCount,
            "schemaVersion": databaseSchemaVersion,
            "modifiedLocal": modifiedTime,
        })

    @app.put("/api/settings/reimbursement-category")
    def setReimbursementCategory():
        categoryId = jsonObject().get("categoryId")
        category = getDatabase().execute(
            """SELECT c.* FROM scopedcategories c WHERE c.id = ? AND c.active = 1
               AND c.reportingRole = 'income' AND c.parentCategoryId IS NULL
               AND NOT EXISTS (SELECT 1 FROM scopedcategories child WHERE child.parentCategoryId = c.id)""",
            (categoryId,),
        ).fetchone()
        if not category:
            raise ValidationError("Reimbursement Category must be an active standalone Income category")
        with getDatabase():
            getDatabase().execute(
                "INSERT INTO applicationSettings (key, value) VALUES ('reimbursementCategoryId', ?) ON CONFLICT(ledgerId, key) DO UPDATE SET value = excluded.value", (str(categoryId),),
            )
        return jsonify({"status": "ok"})

    def transactionHistoryEvents(today=None):
        period = request.args.get("period", "last30Days")
        today = today or date.today()
        if period != "all":
            periodStart, periodEnd, _ = reportingPeriod(
                period, request.args.get("startDate"), request.args.get("endDate"), today,
                ledgerPreferences(getDatabase())["fiscalYearStartMonth"],
            )
        accountId = request.args.get("accountId")
        categoryId = request.args.get("categoryId")
        description = request.args.get("description", "").strip()
        transactionType = request.args.get("type", "all")
        if transactionType not in {"all", "transactions", "transfers"}:
            raise ValidationError("Transaction type is invalid")
        sort = request.args.get("sort", "date")
        direction = request.args.get("direction", "desc")
        if sort not in {"date", "account", "description", "category", "amount"} or direction not in {"asc", "desc"}:
            raise ValidationError("Transaction sort is invalid")
        rows = transactionEventRows(getDatabase())
        # Group the full ledger before any filter so either Account side retains
        # the complete transfer and malformed linked history cannot be disguised.
        events = combinedRecentEvents(rows, limit=len(rows))
        if period != "all":
            events = [event for event in events if periodStart <= event["date"] <= periodEnd]
        if transactionType != "all":
            events = [event for event in events if bool(event["transferId"]) == (transactionType == "transfers")]
        if accountId:
            try:
                selectedAccountId = int(accountId)
            except ValueError as error:
                raise ValidationError("Account ID must be an integer") from error
            events = [event for event in events if selectedAccountId in {event["accountId"], event.get("toAccountId")}]
        if categoryId:
            try:
                selectedCategoryId = int(categoryId)
            except ValueError as error:
                raise ValidationError("Category ID must be an integer") from error
            events = [event for event in events if not event["transferId"] and event["categoryId"] == selectedCategoryId]
        if description:
            events = [event for event in events if description.casefold() in event["description"].casefold()]

        def eventSortValue(event):
            if sort == "amount":
                return event["displayAmountCents"]
            if sort == "account":
                return (event.get("fromAccountName", event["accountName"]).casefold(), event.get("toAccountName", "").casefold())
            if sort == "category":
                return (event["categoryName"] or "").casefold()
            return event[sort].casefold()

        events.sort(key=lambda event: (eventSortValue(event), event["id"]), reverse=direction == "desc")
        if sort == "category":
            events.sort(key=lambda event: event["categoryName"] is None)
        amountMode = request.args.get("amountMode", "any")
        if amountMode not in {"any", "exact", "lessThan", "greaterThan", "between", "withinDollar"}:
            raise ValidationError("Amount filter mode is invalid")
        if amountMode != "any":
            def filterAmount(parameterName):
                amountCents = parseMoneyCents(request.args.get(parameterName))
                if amountCents < 0:
                    raise ValidationError("Amount filter must not be negative")
                return amountCents

            if amountMode == "between":
                minimumCents = filterAmount("amountMin")
                maximumCents = filterAmount("amountMax")
                if minimumCents > maximumCents:
                    raise ValidationError("Minimum amount must not exceed maximum amount")
                events = [event for event in events if minimumCents <= abs(event["amountCents"]) <= maximumCents]
            else:
                amountCents = filterAmount("amount")
                if amountMode == "withinDollar" and amountCents % 100:
                    raise ValidationError("Dollar range amount must be a whole dollar")
                comparisons = {
                    "exact": lambda value: value == amountCents,
                    "lessThan": lambda value: value < amountCents,
                    "greaterThan": lambda value: value > amountCents,
                    "withinDollar": lambda value: amountCents <= value <= amountCents + 99,
                }
                events = [event for event in events if comparisons[amountMode](abs(event["amountCents"]))]
        addSimulatorEligibility(events, rows)
        return events

    def transactionHistorySummary(events):
        return {
            "expenseCents": sum(
                event["displayAmountCents"] for event in events
                if not event["transferId"] and event["categoryRole"] == "expense"
            ),
            "incomeCents": sum(
                event["displayAmountCents"] for event in events
                if not event["transferId"] and event["categoryRole"] == "income"
            ),
            "transferPaymentCents": sum(
                event["displayAmountCents"] for event in events if event["combinedTransfer"]
            ),
        }

    @app.get("/api/description-suggestions")
    def descriptionSuggestions():
        typed = request.args.get("q", "")
        query = descriptionSearchKey(typed)
        if len(query) < 2:
            return jsonify([])

        suggestions = []
        seen = set()
        descriptions = getDatabase().execute("SELECT description FROM scopedtransactions ORDER BY date DESC, id DESC")
        for row in descriptions:
            description = row["description"]
            if description == typed:
                continue
            key = descriptionSearchKey(description)
            if not key.startswith(query) or key in seen:
                continue
            seen.add(key)
            suggestions.append(description)
            if len(suggestions) == 4:
                break
        return jsonify(suggestions)

    @app.get("/api/transactions")
    def listTransactions():
        events = transactionHistoryEvents()
        if request.args.get("includeSummary") == "true":
            return jsonify({
                "transactions": events,
                "summary": transactionHistorySummary(events),
            })
        return jsonify(events)

    @app.post("/api/transactions")
    def addTransaction():
        transactionRequest = jsonObject()
        if transactionRequest.get("alsoLogReimbursement"):
            reimbursement = transactionRequest.get("reimbursement") or {}
            transactionId, reimbursementId = createTransactionWithReimbursement(
                getDatabase(), transactionRequest.get("accountId"), transactionRequest.get("date"),
                transactionRequest.get("description"), transactionRequest.get("categoryId"),
                transactionRequest.get("amount"), transactionRequest.get("pinned", False),
                reimbursement.get("accountId"), reimbursement.get("date"),
                reimbursement.get("description"), reimbursement.get("amount"),
            )
            return jsonify({"id": transactionId, "reimbursementId": reimbursementId}), 201
        transactionId = createTransaction(
            getDatabase(), transactionRequest.get("accountId"), transactionRequest.get("date"),
            transactionRequest.get("description"), transactionRequest.get("categoryId"),
            transactionRequest.get("amount"), transactionRequest.get("pinned", False),
        )
        return jsonify({"id": transactionId}), 201

    @app.post("/api/transactions/bulk")
    def addBulkTransactions():
        bulkRequest = jsonObject()
        createdCount = createBulkTransactions(getDatabase(), bulkRequest.get("rows"))
        return jsonify({"createdCount": createdCount}), 201

    @app.patch("/api/transactions/<int:transactionId>")
    def editTransaction(transactionId):
        transactionRequest = jsonObject()
        updateTransaction(
            getDatabase(), transactionId, transactionRequest.get("accountId"),
            transactionRequest.get("date"), transactionRequest.get("description"),
            transactionRequest.get("categoryId"), transactionRequest.get("amount"),
            transactionRequest.get("pinned", False),
        )
        return jsonify({"status": "ok"})

    @app.delete("/api/transactions/<int:transactionId>")
    def removeTransaction(transactionId):
        deleteTransaction(getDatabase(), transactionId)
        return jsonify({"status": "ok"})

    @app.post("/api/transfers")
    def addTransfer():
        transferRequest = jsonObject()
        transferId = createTransfer(
            getDatabase(), transferRequest.get("date"), transferRequest.get("fromAccountId"),
            transferRequest.get("toAccountId"), transferRequest.get("amount"),
            transferRequest.get("description", "Transfer"),
        )
        return jsonify({"transferId": transferId}), 201

    @app.get("/api/transfer-amount-helper")
    def transferAmountHelper():
        if request.args.get("editing") == "true":
            return jsonify({"eligible": False})
        connection = getDatabase()
        try:
            fromId = int(request.args.get("fromAccountId", ""))
            toId = int(request.args.get("toAccountId", ""))
        except ValueError:
            return jsonify({"eligible": False})
        accountRows = accountBalances(connection, activeOnly=True, accountIds=(fromId, toId))
        accountMap = {row["id"]: row for row in accountRows}
        source, destination = accountMap.get(fromId), accountMap.get(toId)
        if not source or not destination or source["accountClass"] != "cash":
            return jsonify({"eligible": False})
        if destination["accountClass"] == "credit" and destination["accountSubtype"] in {"Credit Card", "Personal Loan"}:
            amountCents = max(0, -destination["balanceCents"])
            if amountCents and source["balanceCents"] >= amountCents:
                return jsonify({"eligible": True, "amountCents": amountCents,
                                "label": f"Use {formatLedgerMoney(amountCents, ledgerPreferences(connection))} (Payoff)", "kind": "payoff"})
        if destination["accountClass"] == "cash":
            amountCents = sinkingFundSummary(connection)["totalPerPaycheckContributionCents"]
            if amountCents and amountCents > 0:
                return jsonify({"eligible": True, "amountCents": amountCents,
                                "label": f"Use {formatLedgerMoney(amountCents, ledgerPreferences(connection))} (Sinking Fund per paycheck)", "kind": "sinkingFund"})
        return jsonify({"eligible": False})

    @app.get("/api/transfers/<transferId>")
    def getTransfer(transferId):
        rows = getDatabase().execute(
            "SELECT * FROM scopedtransactions WHERE transferId = ? ORDER BY amountCents", (transferId,)
        ).fetchall()
        if not validTransferRows(rows):
            raise ValidationError("Transfer is incomplete or invalid")
        fromRow, toRow = rows
        return jsonify({
            "transferId": transferId,
            "date": fromRow["date"],
            "description": fromRow["description"],
            "amountCents": -fromRow["amountCents"],
            "fromAccountId": fromRow["accountId"],
            "toAccountId": toRow["accountId"],
        })

    @app.patch("/api/transfers/<transferId>")
    def editTransfer(transferId):
        transferRequest = jsonObject()
        updateTransfer(
            getDatabase(), transferId, transferRequest.get("date"),
            transferRequest.get("fromAccountId"), transferRequest.get("toAccountId"),
            transferRequest.get("amount"), transferRequest.get("description", "Transfer"),
        )
        return jsonify({"status": "ok"})

    @app.delete("/api/transfers/<transferId>")
    def removeTransfer(transferId):
        row = getDatabase().execute(
            "SELECT id FROM scopedtransactions WHERE transferId = ? ORDER BY amountCents LIMIT 1", (transferId,)
        ).fetchone()
        if not row:
            raise ValidationError("Transfer does not exist")
        deleteTransaction(getDatabase(), row["id"])
        return jsonify({"status": "ok"})

    @app.get("/api/templates")
    def listTemplates(includeEligibility=False):
        forBudgetEditor = request.endpoint == "listTemplates" and request.args.get("forBudgetEditor") == "true"
        rows = getDatabase().execute(
            """
            SELECT tt.*, a.name AS accountName, c.name AS categoryName,
                   a.active AS accountActive, a.accountClass, c.active AS categoryActive,
                   c.reportingRole AS categoryRole,
                   EXISTS(SELECT 1 FROM scopedcategories child WHERE child.parentCategoryId = c.id) AS hasChildren
            FROM scopedtransactionTemplates AS tt
            LEFT JOIN scopedaccounts AS a ON a.id = tt.accountId
            LEFT JOIN scopedcategories AS c ON c.id = tt.categoryId
            """
        ).fetchall()
        templates = []
        for row in sorted(rows, key=lambda row: (row["name"].casefold(), row["id"])):
            template = {key: row[key] for key in row.keys()
                        if key not in ("accountActive", "accountClass", "categoryActive", "categoryRole", "hasChildren")}
            if forBudgetEditor:
                template["budgetEditVersion"] = budgetTemplateEditVersion(row)
                cents = row["enteredAmountCents"]
                template["amountValue"] = "" if cents is None else moneyInputValue(cents)
            if includeEligibility:
                accountEligible = not row["accountId"] or bool(row["accountActive"] and row["accountClass"] != "system")
                categoryEligible = not row["categoryId"] or bool(row["categoryActive"] and not row["hasChildren"])
                template["ordinaryEligible"] = bool(row["active"] and accountEligible and categoryEligible)
                if row["categoryId"] and categoryEligible:
                    template["reportingRole"] = row["categoryRole"]
            templates.append(template)
        return jsonify(templates)

    @app.post("/api/templates")
    def addTemplate():
        templateRequest = jsonObject()
        templateId = createTemplate(
            getDatabase(), templateRequest.get("name"), templateRequest.get("accountId"),
            templateRequest.get("description"), templateRequest.get("categoryId"),
            templateRequest.get("amount"), prefillAmount=templateRequest.get("prefillAmount", True),
        )
        return jsonify({"id": templateId}), 201

    @app.patch("/api/templates/<int:templateId>")
    def editTemplate(templateId):
        templateRequest = jsonObject()
        updateTemplate(
            getDatabase(), templateId, templateRequest.get("name"),
            templateRequest.get("accountId"), templateRequest.get("description"),
            templateRequest.get("categoryId"), templateRequest.get("amount"),
            active=templateRequest.get("active", True), prefillAmount=templateRequest.get("prefillAmount", True),
        )
        return jsonify({"status": "ok"})

    @app.delete("/api/templates/<int:templateId>")
    def removeTemplate(templateId):
        deleteTemplate(getDatabase(), templateId)
        return jsonify({"status": "ok"})

    @app.get("/api/budget")
    def getBudget():
        connection = getDatabase()
        with connection:
            connection.execute("BEGIN")
            budgetSummary = sinkingFundSummary(connection)
            selectedDate = request.args.get("date")
            if selectedDate:
                from database import validateDate
                validateDate(selectedDate)
                selectedDate = datetime.strptime(selectedDate, "%Y-%m-%d").date()
                selectedDateSummary = sinkingFundSummary(connection, selectedDate)
                selectedPlans = {plan["id"]: plan for plan in selectedDateSummary["plans"]}
                for plan in budgetSummary["plans"]:
                    if plan["frequency"] != "monthly":
                        selectedPlan = selectedPlans[plan["id"]]
                        plan["reserveTargetCents"] = selectedPlan["reserveTargetCents"]
                        plan["upcomingExpectedDate"] = selectedPlan["upcomingExpectedDate"]
                budgetSummary["totalReserveTargetCents"] = selectedDateSummary["totalReserveTargetCents"]
            if connection.actorKind != "integration" and (
                request.args.get("includeSavingsGoals") == "true" or request.endpoint == "browserPrintReport"
            ):
                budgetSummary["savingsGoals"] = savingsGoalsSummary(connection, budget=budgetSummary, includeBudgetItems=request.endpoint == "getBudget")
        return jsonify(budgetSummary)

    @app.post("/api/savings-goals/target-preview")
    def previewSavingsGoalTarget():
        return jsonify(savingsGoalTargetPreview(getDatabase(), jsonObject()))

    @app.post("/api/savings-goals")
    def addSavingsGoal():
        return jsonify({"id": saveSavingsGoal(getDatabase(), jsonObject())}), 201

    @app.put("/api/savings-goals/<int:goalId>")
    def editSavingsGoal(goalId):
        return jsonify({"id": saveSavingsGoal(getDatabase(), jsonObject(), goalId)})

    @app.delete("/api/savings-goals/<int:goalId>")
    def removeSavingsGoal(goalId):
        deleteSavingsGoal(getDatabase(), goalId, jsonObject().get("revision"))
        return jsonify({"status": "ok"})

    @app.post("/api/savings-goals/<int:goalId>/allocation-preview")
    def previewSavingsGoalAllocation(goalId):
        return jsonify(savingsGoalAllocation(getDatabase(), goalId, jsonObject()))

    @app.put("/api/savings-goals/<int:goalId>/allocation")
    def allocateSavingsGoal(goalId):
        return jsonify(savingsGoalAllocation(getDatabase(), goalId, jsonObject(), save=True))

    @app.get("/api/budget/template-suggestions")
    def getBudgetTemplateSuggestions():
        return jsonify(budgetTemplateSuggestions(getDatabase(), request.args.get("date")))

    @app.put("/api/settings/budget")
    def saveBudgetSettings():
        settings = jsonObject()
        requiredFields = {"paychecksPerYear", "suggestionRounding", "monthlyDays", "quarterlyMonths", "annualMonths"}
        if set(settings) != requiredFields:
            raise ValidationError("Submit all Budget Settings fields.")
        return jsonify(setBudgetSettings(
            getDatabase(), settings["paychecksPerYear"], settings["suggestionRounding"],
            settings["monthlyDays"], settings["quarterlyMonths"], settings["annualMonths"],
        ))

    @app.put("/api/settings/paychecks-per-year")
    def savePaychecksPerYear():
        paychecksPerYear = setPaychecksPerYear(
            getDatabase(), jsonObject().get("paychecksPerYear")
        )
        return jsonify({"paychecksPerYear": paychecksPerYear})

    @app.put("/api/settings/suggestion-rounding")
    def saveSuggestionRounding():
        roundingCents = setSuggestionRounding(
            getDatabase(), jsonObject().get("amount")
        )
        return jsonify({"suggestionRoundingCents": roundingCents})

    @app.put("/api/settings/budget-suggestion-windows")
    def saveBudgetSuggestionWindows():
        settingsRequest = jsonObject()
        return jsonify(setBudgetSuggestionWindows(
            getDatabase(), settingsRequest.get("monthlyDays"),
            settingsRequest.get("quarterlyMonths"), settingsRequest.get("annualMonths"),
        ))

    @app.post("/api/flexible-budgets")
    def addFlexibleBudget():
        budgetRequest = jsonObject()
        budgetId = createFlexibleCategoryBudget(
            getDatabase(), budgetRequest.get("categoryId"), budgetRequest.get("monthlyTarget")
        )
        return jsonify({"id": budgetId}), 201

    @app.patch("/api/flexible-budgets/<int:budgetId>")
    def editFlexibleBudget(budgetId):
        budgetRequest = jsonObject()
        updateFlexibleCategoryBudget(
            getDatabase(), budgetId, budgetRequest.get("categoryId"),
            budgetRequest.get("monthlyTarget"), budgetRequest.get("active", True),
        )
        return jsonify({"status": "ok"})

    @app.delete("/api/flexible-budgets/<int:budgetId>")
    def removeFlexibleBudget(budgetId):
        deleteFlexibleCategoryBudget(getDatabase(), budgetId)
        return jsonify({"status": "ok"})

    @app.post("/api/expected-income-plans")
    def addExpectedIncome():
        planRequest = jsonObject()
        planId = createExpectedIncomePlan(
            getDatabase(), planRequest.get("templateId"), planRequest.get("expectedDate"),
            templateDraft=planRequest.get("templateDraft"),
        )
        return jsonify({"id": planId}), 201

    @app.patch("/api/expected-income-plans/<int:planId>")
    def editExpectedIncome(planId):
        planRequest = jsonObject()
        updateExpectedIncomePlan(
            getDatabase(), planId, planRequest.get("templateId"), planRequest.get("expectedDate"),
            planRequest.get("active", True),
            templateDraft=planRequest.get("templateDraft"),
        )
        return jsonify({"status": "ok"})

    @app.delete("/api/expected-income-plans/<int:planId>")
    def removeExpectedIncome(planId):
        deleteExpectedIncomePlan(getDatabase(), planId)
        return jsonify({"status": "ok"})

    @app.post("/api/planned-credit-payments")
    def addPlannedPayment():
        planRequest = jsonObject()
        planId = createPlannedCreditPayment(
            getDatabase(), planRequest.get("expectedDate"), planRequest.get("accountId"),
            planRequest.get("description"), planRequest.get("amount"),
        )
        return jsonify({"id": planId}), 201

    @app.patch("/api/planned-credit-payments/<int:planId>")
    def editPlannedPayment(planId):
        planRequest = jsonObject()
        updatePlannedCreditPayment(
            getDatabase(), planId, planRequest.get("expectedDate"), planRequest.get("accountId"),
            planRequest.get("description"), planRequest.get("amount"), planRequest.get("active", True),
        )
        return jsonify({"status": "ok"})

    @app.delete("/api/planned-credit-payments/<int:planId>")
    def removePlannedPayment(planId):
        deletePlannedCreditPayment(getDatabase(), planId)
        return jsonify({"status": "ok"})

    @app.post("/api/sinking-funds")
    def addSinkingFund():
        planRequest = jsonObject()
        planId = createSinkingFundPlan(
            getDatabase(), planRequest.get("templateId"), planRequest.get("frequency"),
            planRequest.get("expectedDate"),
            templateDraft=planRequest.get("templateDraft"),
        )
        return jsonify({"id": planId}), 201

    @app.patch("/api/sinking-funds/<int:planId>")
    def editSinkingFund(planId):
        planRequest = jsonObject()
        updateSinkingFundPlan(
            getDatabase(), planId, planRequest.get("templateId"), planRequest.get("frequency"),
            planRequest.get("expectedDate"), planRequest.get("active", True),
            templateDraft=planRequest.get("templateDraft"),
        )
        return jsonify({"status": "ok"})

    @app.delete("/api/sinking-funds/<int:planId>")
    def removeSinkingFund(planId):
        deleteSinkingFundPlan(getDatabase(), planId)
        return jsonify({"status": "ok"})

    @app.get("/docs")
    def apiDocumentation():
        return send_from_directory(projectDirectory, "docs.html")

    @app.get("/openapi.json")
    def openApiDocument():
        document = json.loads((projectDirectory / "openapi.json").read_text())
        document["info"]["version"] = applicationVersion
        return jsonify(document)

    @app.route("/api/integration-secrets", methods=["GET", "POST"])
    def integrationSecrets():
        connection = getDatabase()
        if request.method == "POST":
            secretRequest = request.get_json(silent=True)
            if not isinstance(secretRequest, dict) or not isinstance(secretRequest.get("label"), str):
                raise ValidationError("Label must be text")
            secretId = createIntegrationSecret(connection, secretRequest["label"])
            return jsonify({"id": secretId}), 201
        return jsonify([dict(row) for row in connection.execute("SELECT k.id, k.label, k.active, k.revoked, k.credentialAvailable, k.creatorMigrationAssigned, u.username AS creatorUsername, CASE WHEN credentialAvailable = 0 THEN 'Credential excluded' WHEN revoked = 1 THEN 'Revoked' WHEN active = 1 THEN 'Enabled' ELSE 'Disabled' END AS status FROM scopedintegrationSecrets k JOIN users u ON u.id = k.creatorUserId ORDER BY k.id")])

    @app.patch("/api/integration-secrets/<int:secretId>")
    def editIntegrationLabel(secretId):
        secretRequest = request.get_json(silent=True)
        if not isinstance(secretRequest, dict) or set(secretRequest) != {"label"}:
            raise ValidationError("Submit only the integration label")
        updateIntegrationLabel(getDatabase(), secretId, secretRequest["label"])
        return jsonify({"status": "ok"})

    @app.post("/api/integration-secrets/<int:secretId>/reveal")
    def revealIntegrationSecret(secretId):
        secret = getDatabase().execute("SELECT secret FROM scopedintegrationSecrets WHERE id = ?", (secretId,)).fetchone()
        if not secret or not secret["secret"]:
            raise ValidationError("Integration credential is unavailable; create a new key")
        return jsonify({"secret": secret["secret"]})

    @app.delete("/api/integration-secrets/<int:secretId>")
    def revokeIntegrationSecret(secretId):
        connection = getDatabase()
        with connection:
            if not connection.execute("UPDATE integrationSecrets SET active = 0, revoked = 1 WHERE ledgerId = currentLedgerId() AND (id = ?)", (secretId,)).rowcount:
                raise ValidationError("Integration secret does not exist")
        return jsonify({"status": "ok"})

    @app.post("/api/integration-secrets/<int:secretId>/state")
    def changeIntegrationState(secretId):
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict) or set(submitted) != {"enabled"} or type(submitted["enabled"]) is not bool:
            raise ValidationError("Submit enabled as a Boolean")
        setIntegrationState(getDatabase(), secretId, submitted["enabled"])
        return jsonify({"status": "ok"})

    @app.route("/api/push", methods=["GET", "POST", "DELETE"])
    def pushEnrollment():
        from push import applicationKey, enroll
        if not configuration["pushNotificationsEnabled"] and request.method != "DELETE":
            if request.method == "POST":
                return jsonify({"error": "Push notifications are disabled by the administrator."}), 403
            return {"enabled": False, "publicKey": None, "endpoints": []}
        connection = getDatabase()
        if request.method == "GET":
            return {"publicKey": applicationKey(connection)[1], "endpoints": [row[0] for row in connection.execute("SELECT endpoint FROM pushSubscriptions WHERE userId = ? AND ledgerId = ?", (g.user["id"], g.user["ledgerId"]))]}
        submitted = request.get_json(silent=True)
        if request.method == "POST":
            with authenticationLock:
                if sessions.get(sessionKey(request.cookies.get("npfSession"))) is not g.browserSession:
                    return jsonify({"error": "Sign In required"}), 401
                enroll(connection, g.user["id"], g.user["ledgerId"], submitted, request.headers.get("Origin") or request.url_root,
                    g.browserSession["installationId"], g.browserSession["client"], g.browserSession["authVersion"], refreshOnly=request.headers.get("X-Background-Request") == "true")
        else:
            if not isinstance(submitted, dict) or set(submitted) != {"endpoint"} or not isinstance(submitted["endpoint"], str):
                raise ValidationError("Submit the installation endpoint")
            with connection:
                connection.execute("DELETE FROM pushSubscriptions WHERE endpoint = ? AND userId = ? AND ledgerId = ?", (submitted["endpoint"], g.user["id"], g.user["ledgerId"]))
        return {"status": "ok"}

    @app.after_request
    def sendPendingPush(response):
        proposalId = g.get("pushProposalId")
        if configuration["pushNotificationsEnabled"] and proposalId and response.status_code < 300:
            try:
                from push import deliverPending
                deliverPending(getDatabase(), g.user["ledgerId"] if g.user else g.integration["ledgerId"], proposalId,
                    request.url_root.rstrip("/") if request.is_secure else None)
            except Exception:
                app.logger.warning("Pending notification delivery failed; the item remains saved")
        invitationId = g.get("pushInvitationId")
        if configuration["pushNotificationsEnabled"] and invitationId and response.status_code < 300:
            try:
                from push import deliverInvitation
                deliverInvitation(getDatabase(), invitationId, request.url_root.rstrip("/") if request.is_secure else None)
            except Exception:
                app.logger.warning("Invitation notification delivery failed; the invitation remains saved")
        return response

    @app.get("/api/pending/status")
    def pendingStatus():
        connection = getDatabase()
        rows = connection.execute("SELECT id, kind FROM scopedpendingSubmissions WHERE status = 'Pending' ORDER BY id").fetchall()
        latestId = connection.execute("SELECT COALESCE(MAX(id), 0) FROM scopedpendingSubmissions").fetchone()[0]
        return jsonify({"count": len(rows), "ids": [row["id"] for row in rows], "latestId": latestId})

    @app.get("/api/calendar")
    def calendarStatus():
        return {"currentDate": date.today().isoformat()}

    @app.get("/api/pending")
    def reviewPending():
        rows = pendingReviewRows(getDatabase())
        return jsonify({**pendingCounts(rows), "rows": rows})

    @app.patch("/api/pending/<int:proposalId>")
    def savePendingRow(proposalId):
        nextVersion = savePendingReview(getDatabase(), proposalId, request.get_json(silent=True))
        return jsonify({"reviewVersion": nextVersion})

    @app.post("/api/pending/summary")
    def summarizePending():
        submitted = request.get_json(silent=True)
        if not isinstance(submitted, dict) or set(submitted) != {"rows"}:
            raise ValidationError("Submit summary rows only")
        summary = pendingReviewSummary(submitted["rows"])
        preferences = ledgerPreferences(getDatabase())
        for kind in ("transaction", "transfer"):
            amountCents = summary[f"{kind}Cents"]
            summary[f"{kind}Display"] = None if amountCents is None else formatLedgerMoney(amountCents, preferences)
        return jsonify(summary)

    @app.post("/api/pending/preview")
    def previewPending():
        row = request.get_json(silent=True)
        if not isinstance(row, dict):
            raise ValidationError("Review fields must be an object")
        kind = row.get("kind", "transaction")
        if kind not in {"transaction", "transfer"}:
            raise ValidationError("Invalid proposal kind")
        values, role = preparePending(getDatabase(), kind, row)
        return jsonify({"ledgerAmountCents": values[3] if kind == "transaction" else None, "reviewedRole": role, "valid": True})

    @app.post("/api/pending/manual")
    def createManualPending():
        proposal, created = submitPendingEntry(getDatabase(), None, request.get_json(silent=True))
        if created: g.pushProposalId = proposal["id"]
        return jsonify(statusResult(proposal)), 201 if created else 200

    @app.get("/api/transactions/<int:transactionId>/pending-snapshot")
    def transactionPendingSnapshot(transactionId):
        if g.user["role"] not in {"owner", "member"}:
            return jsonify({"error": "Owner or Member access required"}), 403
        return jsonify({"snapshot": ledgerMoveSnapshot(getDatabase(), transactionId=transactionId)})

    @app.get("/api/transfers/<transferId>/pending-snapshot")
    def transferPendingSnapshot(transferId):
        if g.user["role"] not in {"owner", "member"}:
            return jsonify({"error": "Owner or Member access required"}), 403
        return jsonify({"snapshot": ledgerMoveSnapshot(getDatabase(), transferId=transferId)})

    def movePendingRequest(transactionId=None, transferId=None):
        moveRequest = jsonObject()
        if set(moveRequest) != {"requestId", "snapshot"}:
            raise ValidationError("Move requires requestId and snapshot")
        proposal, created = moveLedgerToPending(getDatabase(), moveRequest["requestId"], moveRequest["snapshot"], transactionId, transferId)
        if created: g.pushProposalId = proposal["id"]
        return jsonify(statusResult(proposal)), 201 if created else 200

    @app.post("/api/transactions/<int:transactionId>/move-to-pending")
    def moveTransactionPending(transactionId):
        return movePendingRequest(transactionId=transactionId)

    @app.post("/api/transfers/<transferId>/move-to-pending")
    def moveTransferPending(transferId):
        return movePendingRequest(transferId=transferId)

    @app.post("/api/pending/decision")
    def decidePending():
        decision = request.get_json(silent=True)
        if not isinstance(decision, dict):
            raise ValidationError("Decision must be an object")
        count = decidePendingTransactions(getDatabase(), decision.get("decision"), decision.get("rows"), decision.get("approveAll", False))
        return jsonify({"count": count})

    def pageBounds():
        try:
            limit = int(request.args.get("limit", "100"))
            offset = int(request.args.get("offset", "0"))
        except ValueError as error:
            raise ValidationError("limit and offset must be integers") from error
        if not 1 <= limit <= 500 or offset < 0:
            raise ValidationError("limit must be 1 through 500 and offset must be nonnegative")
        return limit, offset

    def statusResult(proposal):
        return {key: proposal[key] for key in ("id", "submissionId", "status", "transactionId", "kind", "transferId", "reviewVersion")}

    @app.get("/api/integration/pending")
    def integrationPending():
        if request.args:
            raise ValidationError("Pending read does not accept query parameters")
        rows = pendingReviewRows(getDatabase())
        return jsonify({**pendingCounts(rows), "rows": rows})

    @app.put("/api/integration/submissions/<int:proposalId>")
    def updateIntegrationPending(proposalId):
        if request.args:
            raise ValidationError("Pending update does not accept query parameters")
        nextVersion = savePendingReview(getDatabase(), proposalId, request.get_json(silent=True), integrationUpdate=True)
        if nextVersion is None:
            return jsonify({"error": "Pending proposal does not exist"}), 404
        return jsonify({"reviewVersion": nextVersion})

    @app.route("/api/integration/submissions", methods=["GET", "POST"])
    def integrationSubmissions():
        connection = getDatabase()
        if request.method == "POST":
            if request.args:
                raise ValidationError("Submission does not accept query parameters")
            proposal, created = submitPendingEntry(connection, g.integration["id"], request.get_json(silent=True))
            if created: g.pushProposalId = proposal["id"]
            return jsonify(statusResult(proposal)), 201 if created else 200
        if set(request.args) - {"limit", "offset", "submissionId", "status"}:
            raise ValidationError("Unsupported submission status filter")
        limit, offset = pageBounds()
        where = "integrationId = ?"
        queryValues = [g.integration["id"]]
        if "submissionId" in request.args:
            where += " AND submissionId = ?"
            queryValues.append(request.args["submissionId"])
        if "status" in request.args:
            if request.args["status"] not in {"Pending", "Approved", "Rejected"}:
                raise ValidationError("Submission status is invalid")
            where += " AND status = ?"
            queryValues.append(request.args["status"])
        total = connection.execute("SELECT COUNT(*) FROM scopedpendingSubmissions WHERE " + where, queryValues).fetchone()[0]
        rows = connection.execute("SELECT * FROM scopedpendingSubmissions WHERE " + where + " ORDER BY id LIMIT ? OFFSET ?", [*queryValues, limit, offset]).fetchall()
        return jsonify({"submissions": [statusResult(row) for row in rows], "total": total, "offset": offset, "limit": limit, "nextOffset": offset + limit if offset + limit < total else None})

    integrationTransactionFilters = {
        "period", "startDate", "endDate", "type", "accountId", "categoryId", "description",
        "sort", "direction", "amountMode", "amount", "amountMin", "amountMax", "limit", "offset",
    }

    def validateIntegrationTransactionIds():
        for filterName, label in (("accountId", "Account"), ("categoryId", "Category")):
            if filterName in request.args:
                try:
                    selectedId = int(request.args[filterName])
                except ValueError as error:
                    raise ValidationError(f"{label} ID must be a positive integer") from error
                if selectedId < 1:
                    raise ValidationError(f"{label} ID must be a positive integer")

    def transactionExportHistory():
        validateIntegrationTransactionIds()
        limit, offset = pageBounds() if "limit" in request.args or "offset" in request.args else (None, 0)
        today = date.today()
        events = transactionHistoryEvents(today)
        page = events if limit is None else events[offset:offset + limit]
        return events, page, today

    @app.get("/api/integration/read/transactions.csv")
    def integrationTransactionsCsv():
        if set(request.args) - integrationTransactionFilters:
            raise ValidationError("Unsupported read filter")
        _, page, _ = transactionExportHistory()

        def csvText(value):
            text = value or ""
            # Keep spreadsheet formula-like descriptions and names literal after CSV parsing.
            return "'" + text if re.match(r"^(?:[\t\r\n]|[\s\uFEFF]*[=+\-@＝＋－＠])", text) else text

        output = StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("Date", "Account", "Description", "Category", "Amount"))
        for event in page:
            writer.writerow((
                event["date"], csvText(event["accountName"]), csvText(event["description"]),
                csvText(event["categoryName"]), moneyInputValue(event["displayAmountCents"]),
            ))
        return Response(output.getvalue(), content_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="transactions.csv"'})

    def integrationSavingsGoals():
        connection = getDatabase()
        with connection:
            connection.execute("BEGIN")
            summary = savingsGoalsSummary(connection)
        for goal in summary["goals"]:
            for field in ("savedValue", "fixedTargetValue", "roundingValue"):
                goal.pop(field)
        return jsonify(summary)

    integrationReads = {
        "accounts": (listAccounts, set()), "categories": (listCategories, set()),
        "templates": (listTemplates, set()), "settings": (listSettings, set()),
        "report-periods": (reportPeriods, set()),
        "dashboard": (getDashboard, {"period", "startDate", "endDate"}),
        "budget": (getBudget, {"date"}), "simulator": (getSimulator, {"plan"}),
        "savings-goals": (integrationSavingsGoals, set()),
        "transactions": (listTransactions, integrationTransactionFilters | {"includeSummary"}),
    }

    printScreens = {
        "dashboard": ("Dashboard", {"breakdown", "hideZeros"}),
        "transactions": ("Transactions", set()),
        "budget": ("Budget", set()),
        "simulator": ("Simulator", set()),
        "settings": ("Settings", set()),
    }
    dashboardBreakdowns = {
        "expenseCategory": "Expense by Category",
        "expenseCategoryAccount": "Expense Details by Category",
        "expenseAccount": "Expense by Account",
        "expenseAccountCategory": "Expense Details by Account",
        "incomeAccount": "Income by Account",
        "netChangeAccount": "Net Transactions by Account",
        "balanceChangeAccount": "Balance Change by Account",
    }

    def renderPrintReport(screen, browser=False):
        if screen not in printScreens:
            return jsonify({"error": "Print report does not exist"}), 404
        screenTitle, printFilters = printScreens[screen]
        readView, readFilters = integrationReads[screen]
        supportedFilters = integrationTransactionFilters if screen == "transactions" else readFilters | printFilters
        if set(request.args) - supportedFilters - ({"ledger"} if browser else set()):
            raise ValidationError("Unsupported print filter")
        preferences = ledgerPreferences(getDatabase())
        context = {}
        if screen == "transactions":
            events, page, today = transactionExportHistory()
            if request.args.get("period", "last30Days") != "all":
                context["periodStart"], context["periodEnd"], _ = reportingPeriod(
                    request.args.get("period", "last30Days"), request.args.get("startDate"),
                    request.args.get("endDate"), today, preferences["fiscalYearStartMonth"],
                )
            report = {"transactions": page, "summary": transactionHistorySummary(events), "total": len(events)}
        elif screen == "simulator":
            # Printable views are read-only, including when opened by an Owner.
            report = getSimulator(repairMissingLinks=False).get_json()
            context["accountNames"] = dict(getDatabase().execute("SELECT id, name FROM scopedaccounts").fetchall())
        else:
            if screen == "dashboard":
                breakdown = request.args.get("breakdown", "expenseCategory")
                hideZeros = request.args.get("hideZeros", "true")
                if breakdown not in dashboardBreakdowns:
                    raise ValidationError("Dashboard breakdown is invalid")
                if hideZeros not in {"true", "false"}:
                    raise ValidationError("hideZeros must be true or false")
                context.update(breakdown=breakdown, breakdownTitle=dashboardBreakdowns[breakdown],
                               hideZeros=hideZeros == "true")
            report = readView().get_json()
            if screen == "budget":
                context["asOfDate"] = request.args.get("date") or date.today().isoformat()
            if screen == "settings":
                category = getDatabase().execute("SELECT name FROM scopedcategories WHERE id = ?",
                                                 (report.get("reimbursementCategoryId"),)).fetchone()
                context["reimbursementCategory"] = category["name"] if category else None
        response = app.make_response(render_template_string(
            (projectDirectory / "reportPrint.html").read_text(encoding="utf-8"),
            screen=screen, screenTitle=screenTitle, report=report,
            money=lambda cents, signed=False: formatLedgerMoney(cents, preferences, signed),
            percent=lambda value: "Unavailable" if value is None else f"{formatLedgerNumber(value, preferences)}%",
            calendarDate=lambda value: formatLedgerDate(value, preferences),
            printStyles=printStylesPath.read_text(encoding="utf-8"), **context,
        ))
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
        )
        return response

    @app.get("/api/integration/read/<screen>.html")
    def integrationPrintReport(screen):
        return renderPrintReport(screen)

    @app.get("/<screen>/print")
    def browserPrintReport(screen):
        return renderPrintReport(screen, browser=True)

    @app.get("/api/integration/read/<resource>")
    def integrationRead(resource):
        if resource not in integrationReads:
            return jsonify({"error": "Read resource does not exist"}), 404
        readView, supportedFilters = integrationReads[resource]
        if set(request.args) - supportedFilters:
            raise ValidationError("Unsupported read filter")
        if "includeSummary" in request.args and request.args["includeSummary"] not in {"true", "false"}:
            raise ValidationError("includeSummary must be true or false")
        if resource == "transactions":
            validateIntegrationTransactionIds()
        result = app.make_response(readView(includeEligibility=True) if resource == "templates" else readView()).get_json()
        if resource == "accounts":
            for account in result:
                account.update(accountEligibility(account))
                if account["accountClass"] == "system":
                    account.pop("balanceCents", None)
                    account.pop("balanceOffsetCents", None)
        if resource == "categories":
            for category in result:
                category["ordinaryEligible"] = bool(category["active"] and not category["hasChildren"])
        if resource == "transactions":
            limit, offset = pageBounds()
            events = result["transactions"] if isinstance(result, dict) else result
            total = len(events)
            envelope = {"transactions": events[offset:offset + limit], "total": total, "offset": offset, "limit": limit, "nextOffset": offset + limit if offset + limit < total else None}
            if isinstance(result, dict):
                envelope["summary"] = result["summary"]
            result = envelope
        return jsonify(result)

    return app


def createHttpServer(app, listenAddress, serverPort):
    # Own these resources so a bind failure also closes Waitress's trigger sockets.
    socketMap = {}
    dispatcher = ThreadedTaskDispatcher()
    try:
        server = create_server(app, host=listenAddress, port=serverPort, ipv6=False,
            # TrustedProxy validates the original peer and only its approved headers.
            clear_untrusted_proxy_headers=False, max_request_body_size=app.config["MAX_CONTENT_LENGTH"],
            map=socketMap, _dispatcher=dispatcher)
        dispatcher.set_thread_count(server.adj.threads)
        return server
    except BaseException:
        dispatcher.shutdown()
        wasyncore.close_all(socketMap)
        raise


def closeHttpServer(server, serverThread):
    server.task_dispatcher.shutdown()
    # Close sockets on the I/O thread; closing a socket during Windows select can fail.
    if serverThread.is_alive():
        server.trigger.pull_trigger(lambda: wasyncore.close_all(server._map))
    serverThread.join()
    wasyncore.close_all(server._map)


def runApplication(app):
    # Bind before prompting so an unavailable port cannot leave setup running
    # without a server. Keep protected terminal input on the main thread.
    configuration = app.config["PLATFORM_CONFIGURATION"]
    listenAddress, serverPort = configuration["listenAddress"], configuration["serverPort"]
    logging.info("Binding server to %s:%s", listenAddress, serverPort)
    server = createHttpServer(app, listenAddress, serverPort)
    serverThread = threading.Thread(target=server.run, name="waitress-server", daemon=True)
    serverThread.start()
    logging.info("Starting No Part Finance %s", applicationVersion)
    logging.info("Database path: %s", app.config["DATABASE_PATH"])
    logging.info("Schema version: %s", schemaVersion)
    logging.info("Waitress server host: %s; port: %s", listenAddress, serverPort)
    try:
        connection = connectDatabase(app.config["DATABASE_PATH"], dailyBackups=True)
        connection.configuration = app.config["PLATFORM_CONFIGURATION"]
        connection.operationalLogs = app.config["OPERATIONAL_LOGS"]
        try:
            ownerConfigured = connection.execute("SELECT 1 FROM ledgerAccess WHERE role = 'owner'").fetchone() is not None
            signInGuidance = "Sign in to use the application." if ownerConfigured else "Complete Owner setup below, then reload to sign in."
            browserAddress = "127.0.0.1" if listenAddress == "0.0.0.0" else listenAddress
            logging.info("Server is running; open http://%s:%s in your browser. %s Keep this terminal open.", browserAddress, serverPort, signInGuidance)
            configureOnStartup(connection)
        finally:
            connection.close()
        # A bounded join keeps Ctrl+C responsive on Windows as well as Linux.
        while serverThread.is_alive():
            serverThread.join(timeout=0.5)
    except KeyboardInterrupt:
        logging.info("Stopping No Part Finance")
    finally:
        closeHttpServer(server, serverThread)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if sys.argv[1:] == ["--version"]:
        print(applicationVersion)
        sys.exit(0)
    if sys.argv[1:] == ["--normalize-26.12-schema"]:
        if not databasePath.is_file():
            sys.exit("The configured database file does not exist.")
        try:
            initializeDatabase(databasePath, allowUnpublishedVersion33=True)
        except (RuntimeError, sqlite3.Error, OSError) as error:
            sys.exit(str(error))
        print(f"Database verified at schema {schemaVersion}.")
        sys.exit(0)
    try:
        app = createApp(clearSavedSessions=not sys.argv[1:])
    except ConfigurationError as error:
        sys.exit(str(error))
    if sys.argv[1:] == ["manage-users"]:
        manageUsers(app.config["DATABASE_PATH"], app.config["PLATFORM_CONFIGURATION"], app.config["OPERATIONAL_LOGS"])
        sys.exit(0)
    if sys.argv[1:]:
        sys.exit("Usage: app.py [manage-users | --version | --normalize-26.12-schema]")
    runApplication(app)
