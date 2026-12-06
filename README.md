# No Part Finance

A small Flask and SQLite personal finance application served by Waitress on Windows and Linux with independently provisioned personal ledgers, each with one Owner, Members, and read-only Auditors.


## Optional server configuration and registration

Set `persistLoginOnRestart = true` in private `platform.conf` and restart to keep valid signed-in sessions across server restarts. Missing/commented settings, no configuration file, and the generated sample default to false. The first transition from memory-only sessions needs fresh sign-in; subsequent restarts retain the original seven-day deadline without renewal. Setting false and restarting clears saved sessions; re-enabling cannot restore them. Logout, password changes/recovery, disabled accounts, and current ledger-access checks still apply immediately. Anonymous sign-in/recovery forms are not persisted. Session tokens are stored only as hashes; all supported exports, CLI installation packages, and recovery backups omit saved sessions and require fresh sign-in after restoration. Keep the database private as before.

The runtime configuration is `platform.conf` beside `app.py`. To configure an installation, rename `platform.conf.sample` to `platform.conf`, edit the needed settings, and restart. The generated sample contains supported defaults and explanations. With no runtime file, registration, email-username enforcement, SMTP, and required verification are off. Startup recreates or refreshes the default-only sample and upgrades an existing runtime file to the current grouped layout, preserving configured values and comments; it never creates a missing runtime file. Missing/commented settings use defaults. If a setting is repeated, the bottom-most active assignment wins; an invalid winning value still stops startup with a clear message. Unknown entries are kept at the bottom under `# --- Extra data (ignored) ---`. Everything below that marker is ignored, including recognized names, so put active settings above it. Older duplicate values are retained as inactive comments. If a file update cannot be written, startup logs a warning and continues with the validated settings. Boolean values accept `true`/`false` case-insensitively. Use `key = value`, surrounding whitespace, and full-line `#` comments. Do not add inline comments to values. The sample is never read as runtime configuration.

Keep the real file private: it may contain your SMTP password. Restrict Windows file permissions or Linux read/write permissions to the administrator and application account. For a single Linux application account, `chmod 600 platform.conf` is one option. Use a dedicated revocable SMTP/app credential where supported, rather than a main mailbox password. The real configuration and `logs/` are ignored by Git. Browser packages exclude them and regenerate a safe default-only sample even if the source sample was deleted. Trusted command-line packages may include real configuration and operational logs, **including with `--no-db`**; keep those installation copies private. Use the browser application-only ZIP when distributing the app publicly.

`enforceEmailUsernames = true` requires email-like usernames of 6–64 characters. Existing Users sign in with their old credentials and complete the required username/name form before ordinary access. First name is required (1–40 characters); last name is optional (0–40). Names provide new-ledger name defaults; existing ledger names remain unchanged. Browser completion preserves the current login and ends other sessions. CLI identity/profile updates require a fresh login. Existing integrations keep their normal authorization rules during required profile completion.

Settings opens My Account by default. Every signed-in User, including Auditors and Users without ledger access, can view their name and username/email. `allowAccountSelfService` defaults to true and permits separate Save name and Change password actions. Password changes require the current password and confirmation; successful name/password changes preserve the current session's fixed expiry and end other sessions. Username changes remain CLI-only. Set `allowAccountSelfService = false` and restart to hide and block optional name/password editing; required profile completion remains available.

My Account also lists your active sessions with browser/operating system, latest IP, sign-in time, and last user activity. Log out one session or all other sessions; the current one is marked. Background refreshes update the latest IP without advancing Last active. Sessions expire 168 hours after sign-in. By default they end on server restart; `persistLoginOnRestart = true` preserves valid sessions for their remaining lifetime. These controls remain available when account self-service editing is disabled.

My Account lists Notification devices separately, including their ledger. Use **Edit Label** in either Sessions or Notification devices to name that browser installation. Your labels survive restarts and notification removal. Disable one enrollment or all your enrollments even when push sending or account editing is disabled. Explicit logout removes that browser installation's enrollments across your ledgers; password change removes enrollments associated with the other active sessions. Natural expiry and server restart preserve enrollments. Re-enable notifications explicitly on the device; disabling server sends does not revoke native browser permission or erase delivered notifications.

Optional password recovery is independent of account editing and defaults off. To enable it, set `allowWebPasswordRecovery = true`, configure valid enabled SMTP, and set `publicApplicationUrl` to the externally reachable HTTPS application origin, such as `https://finance.example.org` (no path, query, credentials, or fragment). Restart after configuration changes; missing dependencies stop startup with a sanitized error. Keep the existing trusted access-control and hosting arrangement.

Forgot password sends a link only for an eligible current email username. Eligibility comes from an emailed verification code or explicit **Trust current email for password recovery** in trusted CLI User details; manual account acceptance alone does not prove mailbox ownership. CLI trust is recorded separately from verification. Changing the username clears eligibility. Existing verified accounts need retained proof for their exact current address; use explicit CLI trust when that proof is unavailable. Non-email usernames retain CLI recovery.

Reset links expire after 15 minutes and work once. A newly issued link replaces its predecessor. Recovery requests use the same public response regardless of account eligibility or throttling. Limits apply independently per submitted account and client IP: 30 seconds apart, 5 attempts per rolling 10 minutes, and 20 per rolling 24 hours. Delivery failures count. Successful recovery logs out all of that User's sessions and removes all their notification enrollments; it preserves login/access restrictions and required profile/verification steps. Password resets/changes and username changes invalidate outstanding links. Browser downloads omit recovery state and still require CLI password setup. Full-installation backups retain private recovery state.

Initial Owner setup remains a trusted terminal operation. `allowWebRegistration = true` offers Register only after that setup. Registration uses the same name/password rules and installation-wide username uniqueness, then offers an explicit Yes/No choice to create a ledger. No ledger or other User's access is granted automatically. Passwords remain 8–128 characters; newly set common passwords are rejected offline, while existing passwords continue working.

To require email codes, enable `requireRegistrationVerification`, `enforceEmailUsernames`, and `smtpEnabled`, and supply valid SMTP connection/sender settings. Missing dependencies stop startup instead of bypassing verification. Disabling new registration does not prevent existing pending Users or username-migration Users from verifying. SMTP supports `starttls` (default port 587) and `tls` (TLS-on-connect, default port 465), with certificate validation and no unencrypted fallback. Both SMTP authentication fields blank use a relay without authentication; otherwise supply both. `smtpTimeoutSeconds = 10` limits each blocking network operation, **not the whole email attempt**. A timeout leaves the account pending and reports that delivery could not be confirmed; check the inbox before requesting another code. There are no automatic delivery retries.

Codes last 10 minutes. Resend requires 30 seconds; sends are limited per account and client IP to 5 per 10 minutes and 20 per 24 hours. Five wrong codes impose a 10-minute cooldown. Limits survive restart. A pending browser registration expires after 24 hours without acceptance; its username becomes available for a new, independent account. Existing established accounts undergoing username migration do not expire. Turning verification off allows unexpired pending Users to sign in with their password; it does not revive expired registrations. Packaging and restores preserve accepted/pending status. CLI user management can update names, find Users without ledgers, and explicitly accept verification without claiming mailbox ownership.

Codes appear in the email body, not the subject. The single code field supports paste/manual entry and advertises one-time-code AutoFill. iPhone Mail/Safari AutoFill detection has not been verified; manual entry remains available.

### Dashboard refresh, notifications, and offline access

Dashboard refreshes when you return to the app, retaining displayed values and form drafts while updating. When offline caching is enabled and a matching snapshot exists, initial Dashboard loads show saved account balances after checking your session and ledger access. The existing status beside Hide zeros shows Updating and the saved time, with the subtle offline background tint until fresh results arrive. Navigation remains normal; saved reporting totals and selections are not used for this preview. A visible-page 60-second check refreshes Pending counts on all authorized pages and updates Dashboard periods/totals after a calendar date change. Review Pending stays in the top Dashboard/Transactions actions; new arrivals show a yellow toast until closed or reviewed.

Offline storage and system push are administrator opt-ins in `platform.conf`, both defaulting to `false` when omitted:

```ini
pwaOfflineEnabled = false
pushNotificationsEnabled = false
```

Set either value to `true` and restart the server to enable it. The manifest remains available and the app remains installable in every combination. Turning offline access off clears this application's saved snapshots and shell caches when each installation next connects, including from the sign-in page; disconnected devices cannot learn the change until reconnection. Turning push off blocks enrollment and delivery for Pending items and ledger invitations; native permission and saved subscriptions remain available for later re-enabling. In-app Pending toasts are unaffected. Both startup scripts and generated application packages include this configuration support; samples always use false defaults.

On a supported HTTPS installation, open Settings → System → Notifications and select Enable notifications for this device and ledger. The browser permission request occurs only after that action. On iPhone/iPad, use the installed Home Screen app. Other devices and ledgers enroll independently. An enabled installation also receives invitations to your user account; the same device is notified once even when enrolled for multiple ledgers. Disable all ledger enrollments on that installation to stop invitation pushes. Disable notifications stops that enrollment; in-app toasts need no permission. System notifications use generic text and open Pending in a new window after normal sign-in/access checks. Browser rules can also show a system notification while the app is visible. After updating an existing installation, open Settings System inside the HTTPS installed app once to refresh its notification sender metadata; permissions need not be reset. Check logs/startup.log for safe provider HTTP failure status if delivery fails. Web Push uses browser-vendor push services and requires outbound internet access; it has no delivery retry queue and delivery failure does not affect saved Pending items.

Offline Dashboard preparation is automatic in supported secure contexts after an online Dashboard visit. The reverse proxy supplies HTTPS; no separate offline permission prompt is needed. Snapshots include all Dashboard sections and the usual five recent rows, with disabled saved reporting selections. Only ledgers visited online are cached. While offline, the navigation area shows the saved timestamp, writes are disabled, and Settings provides cache status, Clear offline data, and View cached Dashboard. The Ledger selector can switch between saved snapshots; uncached ledgers are unavailable. Storage is best effort and may be cleared by the browser. Logout clears this User's snapshots. Local snapshots contain financial information and remain readable to the previously signed-in user offline; remote access revocation cannot be discovered until reconnection. No offline transaction entry or queued writes are implemented.

### Trusted CLI deletion

Run `./startLinux.sh manage-users`, `startWindows.bat manage-users`, or `python app.py manage-users` and choose Delete User or Delete Ledger. Select a target, review its ID and consequences, and type that exact ID to confirm. Cancellation changes nothing. Both operations require a verified full-installation SQLite backup in the application's `backups/` folder before deletion; failure aborts deletion. Backups contain credentials and financial history and must remain private.

Deleting a Ledger permanently removes all its contents, including audit history, while preserving Users and other ledgers. Deleting a User is blocked while they own any ledger. Otherwise their memberships, credentials, and sessions are removed, retaining a minimal Deleted user identity for historical attribution. Their transactions and historical audit text in surviving ledgers remain unchanged. The old username can be reused only by a new independent identity. Ledger deletion does not automatically delete users left without memberships. Restore a pre-deletion full database backup using the existing stopped-server recovery procedure if recovery is needed.

## Reverse proxy and logs

For NGINX, set `trustedProxyAddresses` to its exact application-facing source IP (comma-separated IPv4/IPv6 addresses). This is the internal/source address the app sees, not your home's dynamic public IP or DDNS hostname. A different routable subnet is fine; if source NAT intervenes, the configured source must identify only trusted proxy traffic. Prefer a static address or DHCP reservation. Dynamic public-IP changes do not require application edits when the proxy source stays stable.

The trusted proxy must append/overwrite `X-Forwarded-For` and overwrite `X-Forwarded-Proto` with the original HTTP/HTTPS scheme. The app trusts the rightmost value only from the configured peer; direct callers' forwarding headers are ignored. Missing headers keep direct-connection behavior and generate one understandable warning per condition per server run. This keeps access working, but missing scheme information can prevent Secure cookies and missing client-IP information can combine visitors' rate limits. Malformed supplied values from a trusted proxy return HTTP 400. External routing, HTTPS certificates, firewall rules, and production hosting remain administrator responsibilities; Waitress retains those headers for the application's exact-peer validation rather than enabling a second proxy-trust policy. Proxy support does not authorize direct public exposure.

Plain-text logs are in `logs/startup.log`, `logs/email.log`, and `logs/userManagement.log`, with timestamps and understandable outcomes. Each rotates at 1 MiB with three retained copies. They contain no passwords, verification codes, tokens, SMTP transcripts, or raw configuration values. They do not replace the database audit history. For email problems, read `email.log` and check the SMTP settings indicated by the message; never disable certificate validation to work around a certificate error.


## Development status

Version 26.10.30 adds Dashboard refresh on return, visible-page Pending checks and persistent arrival toasts, opt-in Web Push, automatic read-only offline Dashboard snapshots, and trusted CLI deletion of Users and whole Ledgers with verified database backups. Existing financial calculations and ledger isolation are preserved. General browser-based account management remains deferred.

## License

Copyright (C) 2026 Austin Pritchett.

No Part Finance is licensed under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`). See the license for redistribution terms and the disclaimer of warranty.

## Screenshots

All screenshots show AI-generated fictional finances from the included demo database. Account names, employers, merchants, amounts, and planning records are invented; no personal financial records or existing credentials are included.

**Dashboard** — account balances, credit utilization, and category reporting.

![Dashboard with fictional account balances and expense reporting](screenshots/dashboard.jpg)

**Transactions** — searchable history, refunds, and combined transfers.

![Transaction history using fictional merchants and amounts](screenshots/transactions.jpg)

**Budget** — recurring expenses, flexible targets, sinking funds, and expected income.

![Budget planning with fictional recurring expenses](screenshots/budget.jpg)

**Simulator** — explore planned spending and transfers without changing the ledger.

![Simulator worksheet and projected balances using fictional finances](screenshots/simulator.jpg)

## Try the demo

The GitHub source checkout includes `finance.demo.db`, with 740 ledger rows from January 1 through October 15, 2026, including 108 two-row transfers, realistic payroll and spending, refunds, templates, Budget configuration, and three Simulator plans. It is a freshly created fictional database with separate demo users. It contains no copied personal records, original password hashes, or integration secrets. Dates are fixed; select October 2026 or a custom range if the current reporting period is empty. The optional demo fixture is available in a Git checkout. Release packages and source archives omit it.

Keep the supplied fixture unchanged by making a working copy. From the application folder on Linux:

```sh
cp finance.demo.db finance.demo-working.db
FINANCE_DATABASE_PATH="$PWD/finance.demo-working.db" ./startLinux.sh
```

On Windows Command Prompt:

```bat
copy finance.demo.db finance.demo-working.db
set "FINANCE_DATABASE_PATH=%CD%\finance.demo-working.db"
startWindows.bat
```

Stop any existing server first, then open `http://127.0.0.1:5000`. These public credentials work only with the demo fixture:

| Access | Username | Password |
| --- | --- | --- |
| Owner (editable demo) | `demo-owner` | `Demo-Harbor-2026!` |
| Auditor (read only) | `demo-auditor` | `Demo-View-2026!` |

Use the demo only on a trusted local machine or LAN, under the same hosting boundary as the application. Do not use these public passwords for personal finances. Demo edits persist in the working copy; stop the demo before replacing that copy to reset it. Never copy the demo over an existing personal database.

To return to the normal database, stop the demo and run the launcher without `FINANCE_DATABASE_PATH` (Linux: `unset FINANCE_DATABASE_PATH`; Windows: `set "FINANCE_DATABASE_PATH="`). The default remains `finance.db`; the demo does not change normal startup or seed a personal installation.

## Entry shortcuts

Open `/new-transaction` for a new transaction or `/new-transfer` for a new transfer or payment. For Owners and Members, each shortcut opens the existing form over the Dashboard. Closing or saving the form returns to the Dashboard.

## Source checkout and private files

After cloning or downloading the repository, run the appropriate launcher described below. Normal startup creates a fresh private `finance.db`; trying the demo requires the explicit database selection above.

`.gitignore` excludes private SQLite databases and sidecars, backups, generated ZIP packages, legacy CSV/TSV exports, virtual environments, caches, local secrets, and editor/Codex artifacts. Only the fictional `finance.demo.db` is deliberately included. Keep real financial information out of source files and screenshots as well as database files. Private database-inclusive packages remain excluded from Git.

## Optional server manager

[NPF Server Manager](https://github.com/ajpri/NPF-Server-Manager) provides installation, background service management, manual updates, and backup/recovery tools for No Part Finance on supported Linux and Windows systems. It includes an HTTPS management interface and command-line tools. See its README for supported platforms and setup instructions.

## First installation

1. Download the **application-only** ZIP supplied for the release. Its filename contains `-no-db-`. If downloading from an existing installation, use **Settings → System → Application Package → Download application only**. Database-inclusive packages contain private financial data and credentials and are not the public download.
2. Extract the entire ZIP (Windows: **Extract All**) into a new folder you can write to, then open the extracted `No-Part-Finance` folder. Do not run files inside the ZIP or extract over an existing installation for a fresh start. Keep all extracted files together.
3. Install **Python 3.12**, the installation verification baseline. On Windows, use the standard installer from [Python.org](https://www.python.org/downloads/windows/), include pip and the Python launcher, and select **Add Python to PATH**. A per-user installation is sufficient; do not use the embeddable package. See the [Python Windows installation guide](https://docs.python.org/3.12/using/windows.html). On Linux, use your distribution's Python 3.12 installation instructions and include its virtual-environment (`venv`) and pip support; some distributions provide these separately. Python must be available as `python3` or `python`.
4. Run the appropriate start script below. The first run needs internet access to download dependencies. You do not need to activate an environment or install application dependencies manually.

On Windows, double-click `startWindows.bat` or run it from Command Prompt:

```bat
startWindows.bat
```

On Linux, open a terminal in the extracted `No-Part-Finance` folder and run:

```sh
./startLinux.sh
```

If extraction did not preserve executable permissions, run `chmod +x startLinux.sh` once, then retry.

Installation verification used an isolated extracted package on Windows with Python 3.12.14. Linux instructions were checked against the launcher, but Linux startup has not been executed in the current verification environment.

Each launcher runs from its own folder, creates a local `.venv` when needed, checks pip (attempting repair if missing), installs `requirements.txt` there, and starts the application. An existing healthy environment is reused; dependencies are checked on each launch. Application packages are not installed globally.

On a fresh installation, startup creates `finance.db` in the extracted application folder. It starts without user-owned Accounts, Categories, financial history, or default login credentials; the built-in External System Account is not a personal Account. Keep the terminal open while using the application. The server starts before the command-line Owner setup prompt: you can open `http://127.0.0.1:5000` immediately to see configuration instructions. Complete Owner setup in the terminal, then reload the browser to sign in; no server restart is needed.

## Installation troubleshooting

- **Python is not found:** install Python as described above, then reopen the terminal and retry. On Windows, check that the Python launcher or Python is on PATH.
- **Virtual-environment or pip setup fails:** repair the Python installation or install your distribution's venv/pip component, then rerun the start script. Do not delete an existing environment or database as a first troubleshooting step.
- **Dependencies fail to download or install:** read the terminal error, check internet access and the Python installation, then rerun the script. If a double-clicked Windows window closes, run `startWindows.bat` from an already-open Command Prompt to see the error.
- **Files cannot be created:** extract into a folder your user can write to. The launcher needs to create `.venv`, and the application needs to write its database there.

## Direct Python alternative

The start scripts are the normal installation path. If you prefer to manage the environment yourself, these Linux commands perform the same basic setup:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python app.py
```

On Windows, use `py -3.12 -m venv .venv`, then `.venv\Scripts\python.exe -m pip install -r requirements.txt` and `.venv\Scripts\python.exe app.py` instead. No environment activation is required.

To keep the database elsewhere, provide a platform-appropriate path:

```sh
FINANCE_DATABASE_PATH=/srv/personal-finance/finance.db python app.py
```

## Ledger isolation and portable downloads

Financial records, settings, integration keys, and audit history belong to a ledger. The server resolves ledger access from the signed-in User or integration credential; request IDs cannot select another ledger. Existing records are migrated into one UUID-identified ledger, preserving financial values, IDs, credentials, and history. Its initial name comes from the Owner's username. The application creates a verified pre-migration backup before upgrading; failure stops startup. Users sign in again after restart.

Owner-only **Download Backup** and **Download with database** include only the current ledger and its associated Users/memberships, financial/planning records, Pending entries, key metadata, and audit history. They omit all password hashes and integration secret values. No download option can include those credentials. Pending sharing invitations are excluded. Downloads are assembled in temporary storage, never retained in `packages`, and leave the source unchanged.

On the downloaded installation, run `startWindows.bat manage-users`, `./startLinux.sh manage-users`, or `python app.py manage-users` and reset each retained User's password through trusted CLI management before that User can sign in. Password setup does not enable a Disabled login or membership. Exported integration keys cannot connect or become usable through Enable; create fresh keys. CLI full-installation packages and pre-migration backups retain their separate credential-bearing recovery behavior.

To run a downloaded copy, stop the destination application and place its database at the configured database path, preserving any old database and sidecars first. Start a compatible application version and sign in again. This is a standalone copy or recovery, not a merge or synchronization with another populated installation. Use the same application and existing trusted hosting arrangement. Command-line database-inclusive packaging and pre-migration backups retain the complete installation database, including all ledgers.

Persistent ledger changes are recorded atomically in append-only audit history with actor identity, time, and relevant before/after values. Passwords, password hashes, integration secret values, and session tokens are excluded from audit content. Logging starts with this feature and does not invent past changes. Owners, Members, and Auditors view their authorized ledger history in Settings → Audit log.

## Users and integrations

One **Owner is required** to sign in and use the application. On first startup, type `y` at the command-line setup prompt, choose an Owner username, and enter the same password twice. Passwords must contain 8–128 characters; spaces are allowed and preserved. Typing a password displays no characters, including asterisks. Use an interactive Command Prompt or terminal that supports protected password input. There are no default credentials.

After the Owner is saved, you may create one **optional read-only Auditor**. Press Enter or type `n` to skip it. The saved Owner can sign in even if Auditor setup is skipped, interrupted, or fails.

The server stays available while the setup prompts wait for input. Pressing Enter or declining the initial Owner prompt leaves it running, but sign-in and financial access remain unavailable until an Owner is created. Interrupted or failed input also leaves the server running. Incomplete user creation saves no user; any user whose creation already succeeded remains saved. If no Owner exists, the next normal startup offers Owner setup again.

Manage users only from the command line:

```text
startWindows.bat manage-users
./startLinux.sh manage-users
python app.py manage-users
```

To retry setup, run the appropriate command above from the application folder (Windows: Command Prompt; Linux: terminal). If the server is still running, use a second terminal in the same folder. Choose **Create Owner** if missing, or **Create Auditor** for optional access. Password mismatch or validation errors allow correction through the existing menu; interrupted or unavailable protected input closes it, and you can run the command again. General User account management remains command-line only; sharing and ledger creation are available in Settings → Ledger & Sharing.

The menu lists/searches Users in pages of 20, creates Owners with separate ledgers, and creates Auditors for an explicitly selected ledger. Select a User to rename them, reset their password with confirmation, or disable/re-enable Auditor ledger access. Users and memberships are retained during disablement; the separate trusted CLI deletion actions below require explicit ID confirmation and a verified backup. Renaming a User leaves the ledger name unchanged. Details show the last successful sign-in in server-local time with timezone and UTC offset, or Not recorded. User details also controls administrative Login Enabled/Disabled status independently from Auditor ledger access. Disabling an Owner blocks that ledger's integration authentication while preserving each key's own state; Auditors remain independent. Re-enabling login or access requires fresh sign-in and never enables the other status automatically. Exiting the menu does not start the server. If it is stopped, run `startWindows.bat` or `./startLinux.sh` without `manage-users`. Once the server is running, open `http://127.0.0.1:5000` in your browser and sign in with your configured username and password; if the browser showed incomplete setup, reload it. Keep the server terminal open.

Owners and Auditors can open **Settings — Audit log** to view their ledger’s recorded changes. Choose 10, 50, 100, or 250 items per page and use Previous/Next; the URL preserves pagination. New transfer operations are combined. Older transfer rows without operation identity remain labeled legacy history; no historical grouping is guessed. The viewer cannot change or delete events.

Sign-in records the last successful login in UTC; failed attempts and ordinary session activity do not change it. CLI display comes in a later milestone. Five consecutive failed attempts for a normalized username trigger a five-minute cooldown, alongside the existing per-IP limit. Successful sign-in resets failures; cooldown expires automatically and blocked attempts do not extend it. No permanent account disabling is introduced here.

Sign-in sessions expire 168 hours after login without renewal; logout and password reset invalidate them earlier. Server restart also invalidates them unless optional persistent login is enabled. Settings provides Log Out.

The Owner can create labeled Integration Secrets in Settings → Integrations. Each key belongs permanently to that ledger. Disable/Enable reversibly blocks/restores authentication with the same key; Revoke is permanent. Existing revoked keys remain revoked after upgrade, and proposals remain available for review. Public `/docs` and `/openapi.json` describe authenticated reads, ordinary and transfer/payment proposals, explicit entered signs, retries, and each integration's own status. Bearer integrations can read every current Pending item through GET /api/integration/pending and update one through PUT /api/integration/submissions/{proposalId}, including Manual entries, moved events, other integrations’ proposals, and Owner-edited items. Updates reuse Python validation and existing reviewVersion checks and leave the item Pending; only an Owner or Member approves or rejects. Integrations cannot delete proposals, create Manual entries, move ledger events, update terminal items, or write directly to the ledger. The existing submission-status endpoint retains each integration’s own history.

New Transaction and New Transfer/Payment offer **Save as Pending** alongside normal ledger **Save**. Pending saves close the form and label the proposal **Manual**, preserving the entered Date (including future dates), editable Template prefills, and ordinary Pin. Uncheck **Also log reimbursement** to save a single Pending item. Positive Expense/Income entries use their Category Reporting Role; negative Expense entries are refunds and negative Income entries are reversals. Transfer Amount is always positive and direction comes from From/To Accounts.

Owners and Members review `/pending` in **Transactions** and **Transfers** sections. Dashboard and **Review Pending** show one total plus the kind breakdown; a transfer counts once. Save Row and Enter save corrections while leaving the item Pending; Cancel Changes restores saved values. Selected decisions can mix both kinds and sources. **Approve All Pending** requires every row saved and valid, confirms the total and breakdown, and rejects the entire batch if the queue or reviewed values changed. Check inline validation and any changed Category Reporting Role before approval. Approval atomically records ordinary rows and both zero-sum transfer rows; Pending/Rejected items affect no balances, reports, Budget, or Simulator, and no date automatically approves them.

In a persisted categorized Transaction or valid Transfer/Payment editor, **Move to Pending** captures the saved event as a new Manual proposal and immediately removes its contribution from balances and reports. Save or cancel editor changes first, then review the confirmation. Account balance offsets are unchanged. Uncategorized imported Opening Balance/Balance Adjustment history and invalid transfer pairs cannot move. Original Date and Pin are captured; later review may correct the Date or unavailable references. Rejecting leaves the event out of the ledger. Approval creates new ledger rows, without restoring original IDs. Previously Approved integration proposals retain their own status and retry identity.

Moving also keeps every linked Simulator row and all its saved values, marks it not executed, and clears its ledger link. Those rows affect projections again. Later Pending approval never automatically relinks or executes them. Repeated submissions and moves use durable request identities; a retry does not create duplicate activity.

Account editing offers **Pin in account selectors** for active Cash/Credit Accounts. Operational selectors show eligible pinned Accounts first, alphabetically, without duplicates or a default. Archiving clears the pin; External cannot be pinned. History filters and informational lists ignore pins. Settings shows pin state within its existing Account class tables.

Monthly Recurring, Sinking Funds, and Expected Monthly Income can create or edit shared transaction templates directly in Budget. Choose an existing template or **Create new template**, then update the inline **Template details**. The template and plan save together. **Prefill Amount** controls transaction entry while Budget uses the saved template amount.

### Ledger preferences

In **Settings → Ledger & Sharing**, the Owner can choose the ledger's display currency, fiscal year start month, and locale. A fiscal year beginning outside January adds fiscal reporting periods to Dashboard and Transactions.

### Transfer ledger ownership

For a voluntary handoff, open **Settings → Ledger & Sharing** as the current Owner, select an active Member, and confirm with your current password. The Member accepts or declines on **Pending**. You can cancel before acceptance. Offers expire after seven days. On acceptance, the Member becomes the new Owner and you keep Member access.

For recovery when the Owner is unavailable, run the existing `manage-users` command and choose **Recover Ledger Ownership**. Select the ledger and the new Owner, review the ledger UUID and usernames, and type the displayed confirmation. **Keep as Member** is the default for the previous Owner. Choose **Revoke ledger access** to remove their access to just that ledger. Recovery takes effect immediately and cancels a pending web offer.

## Your first transaction

After signing in as Owner:

1. Open **Settings → Accounts → New Account**. Name a Cash Account, such as Example Checking, and enter its current balance as Opening Balance. Leave the optional minimum blank. The starting balance creates no transaction and does not count as Income or Expense.
2. Open **Settings → Categories → New Category**. Create a spending Category, such as Groceries, with Reporting Role **Expense**, and an income Category, such as Paycheck, with Reporting Role **Income**. Parent can remain **None**. These names are examples, not required configuration; the role determines financial meaning and cannot change once the Category has transactions.
3. Return to Dashboard and choose **+ Transaction**. Leave Template as **None**, check the Date (today by default), select the Account, enter a Description, select a Category, and enter a positive Amount for ordinary spending or income. Choose **Save**.

For example, an Example Checking opening balance of `$500.00` followed by a `$12.50` Expense transaction leaves `$487.50` and reports `$12.50` Expenses. Recording `$100.00` with an Income Category then leaves `$587.50` and reports `$100.00` Income. Opening balance is excluded from both totals. Saved Accounts, Categories, and transactions remain after restarting.

One active personal Account and one active selectable Category are enough for ordinary entry; you can add other Categories as needed. Credit Accounts, Templates, reimbursement configuration, Budget, and Simulator are optional. An Auditor can view the setup and recorded activity, but asks the Owner to create or change it.

## Everyday operation

Start an existing installation with `startWindows.bat` on Windows or `./startLinux.sh` on Linux, using the commands under [First installation](#first-installation). Keep the server terminal open. On the host computer, open `http://127.0.0.1:5000` in your browser.

To stop the application, press **Ctrl+C in the server terminal** and wait for the server to exit; Windows may also ask whether to terminate the batch job. Closing the browser does not stop the server. To restart, run the same start script again, reopen or reload the application, and sign in with your existing Owner or Auditor username and password. Saved users and financial data remain in the database. Valid browser sessions survive restart only when `persistLoginOnRestart = true`; the default is false.

The default database is `finance.db` beside `app.py` in the application folder. If `FINANCE_DATABASE_PATH` is set, the application uses that path instead; check the startup terminal's `Database path:` line. Supply the same override whenever starting the application or managing users. Use an absolute path to avoid confusion: a relative override resolves from the start script's folder, or from the current working directory when using direct Python commands. The application creates a new database if the selected file is missing, so confirm the configured path before starting.

### Access from a trusted LAN and deployment boundary

Both start scripts install Waitress from `requirements.txt` and run the same Flask application through that production WSGI server. Direct `python app.py`, `python app.py manage-users`, and `python app.py --version` remain supported after installing the requirements. Startup serves requests while initial Owner/Auditor setup waits for protected input on the main thread; binding failures stop before setup. Ctrl+C shuts down the server's workers and sockets. Both start scripts use `platform.conf` to choose the HTTP port and IPv4 listening address. Missing or commented settings retain these defaults:

```ini
serverPort = 5000
listenAddress = 0.0.0.0
```

`serverPort` accepts whole numbers from 1 through 65535. `listenAddress = 0.0.0.0` listens on all IPv4 interfaces; `127.0.0.1` or `localhost` permits local access only. A specific local IPv4 address listens only on that address. `localhost` is case-insensitive and resolves explicitly to `127.0.0.1`; other hostnames, IPv6 addresses, subnets, and URLs are not accepted. Restart after changes. Invalid settings stop startup; an unavailable address, occupied port, or insufficient binding permission also prevents startup before Owner setup. The terminal reports the selected address/port and browser URL. The examples below use the default port; substitute your configured port.

On another device connected to the same LAN, open:

```text
http://<computer-lan-ip>:5000
```

Use the LAN address of the computer running the application; do not use `0.0.0.0` in the browser address. Your operating-system firewall may ask you to allow inbound access to the configured port (5000 by default). Local-only listening does not accept LAN connections.

Every installation requires an Owner; sign in with your configured Owner or optional read-only Auditor credentials. Use LAN access only on a trusted private network. Remote integrations require HTTPS at your deployment boundary.

The documented arrangement is host-computer or trusted-LAN use. Waitress replaces the development server; Flask still handles application requests. Authentication and a production WSGI server alone do not authorize direct public internet exposure. Public access still requires an external access-control and HTTPS/proxy arrangement. This guide does not configure hosting infrastructure or HTTPS certificates; explicit application-side proxy trust is described above.

## Updating safely

1. While the existing installation is running, create an independent manual backup using [Backup and restore](#backup-and-restore), and save it outside the files you will replace. Retain the previous application files and record the configured database path and any environment overrides or launcher customizations.
2. [Stop the application](#everyday-operation) before replacing files.
3. Extract the new **application-only** ZIP (filename contains `-no-db-`) into a separate folder. Copy the contents of its `No-Part-Finance` folder into the existing application folder, replacing the packaged application files. Do not replace the existing installation folder wholesale or copy a database-inclusive package over it. Preserve the configured database, `.venv`, `backups`, and local configuration. Configuration stored in SQLite stays with the database; environment overrides and deployment configuration are not included in application-only packages. Reapply any intentional launcher customizations after replacement.
4. Run the appropriate start script with the same `FINANCE_DATABASE_PATH` override, if used. The launcher reuses `.venv` and installs the new requirements. Check the terminal for startup errors and the expected database path, then sign in again. Check the application version in **Settings → System**, familiar balances, and transaction history. If an existing installation unexpectedly asks you to create an Owner, stop and check the database path before proceeding.

### Install on desktop or iPhone

PWA metadata is available for an HTTPS installation served at the domain root. HTTPS remains the reverse proxy's responsibility. The app opens in a standalone window where supported, using the existing Dashboard and Sign In flow. Installation does not replace the running server or network connection. The shared service worker supports administrator-enabled read-only offline Dashboard snapshots and opt-in Pending notifications. Writes require an online server response; there is no queued save, automatic replay, or background sync.

The four PNG icons are supplied, served publicly, and included in both portable-package variants. Editable SVG sources and export instructions are in `assets/README.md`. Icon dimensions, public responses, and package contents are verified. The user confirmed successful iOS and browser installation on October 18, 2026; browser and operating-system versions were not recorded.

Desktop Chrome users can use the browser's Install control when offered. On iPhone, open the HTTPS app in Safari, choose Share, then Add to Home Screen (and Open as Web App if that option is offered). Names may be truncated by the platform. Other browsers retain ordinary website access and may provide their own installation controls. Localhost can support development checks, but plain HTTP over a LAN is not equivalent to a secure installation.

The launch background is dark (`#202124`); supported browser UI follows the existing Light/Dark/System theme. Platform launch-screen and installation behavior can differ. This feature does not change the trusted self-hosted deployment boundary or provide production hosting.

### Automatic schema upgrades and failures

Startup uses SQLite's schema version to apply required supported upgrades automatically before serving requests. Before upgrading an older compatible database, it checks integrity and creates a consistent SQLite backup in `backups` beside the configured database. The unique filename includes the source version, target version, and timestamp, such as `pre-migration-v19-to-v20-<timestamp>.db`. After migration, startup checks foreign keys, integrity, and the final schema version. New databases and databases already at the current schema receive no migration backup.

If creating or verifying the pre-upgrade snapshot fails, startup stops before migration and leaves the original database unchanged. Incomplete, empty, or invalid snapshots are never used for recovery. If migration or final verification fails after a verified snapshot exists, the application restores that snapshot, retains it, and stops startup. If recovery also fails, the error reports both failures and the verified snapshot path for manual recovery; it does not claim successful restoration. Keep the independent manual backup made before updating.

After an upgrade failure, keep the application stopped, retain the terminal error, and preserve the database and backup files before attempting recovery. Do not assume a failed migration backup is usable or repeatedly restart without resolving the error. Check errors about file permissions or storage, and use a known-good independent backup if recovery is needed; see [Backup and restore](#backup-and-restore).

A database with a schema newer than the application supports is rejected with a `newer than supported` error. Use application files that support that schema. Merely reinstalling older application files does not downgrade an upgraded database, and having a migration backup does not guarantee that the older application can open it. Returning to an earlier installation requires a compatible database snapshot and matching application files; restoring an earlier snapshot loses changes made since it was taken.

**Unpublished 26.12 databases.** The 26.12 release uses schema 32. For a recovery copy from the earlier 26.12 build that reported schema 33, use the normal stopped-server restore procedure to put the snapshot at the configured database path. Before starting the server, run `python app.py --normalize-26.12-schema` with the same Python environment and `FINANCE_DATABASE_PATH`. The command creates a verified recovery copy before converting the database. It is intended only for known unpublished 26.12 copies.

## Backup and restore

As Owner, use **Settings → System → Database Backup → Download Backup** while the application is running. It creates a consistent SQLite snapshot using SQLite's supported backup API; do not make a live backup by copying the actively used database file. Save the downloaded `finance-backup-YYYY-MM-DD.db` outside the installation folder and confirm the download completed. An Auditor cannot download database backups.

### Restore an existing installation

1. Locate the configured database using [Everyday operation](#everyday-operation), then stop the application and wait for the server to exit. Do not replace a database while the application is running.
2. Preserve the existing database under a separate name or in a separate location before replacement. Keep any associated SQLite sidecar files with that preserved database if present; do not leave old sidecars beside the replacement. Keep the downloaded backup unchanged as well.
3. Copy the backup to the exact configured database path and filename. For the default configuration, this is `finance.db` beside `app.py`; for `FINANCE_DATABASE_PATH`, use that configured location instead. A downloaded backup's original filename is not automatically selected by startup. Keep the application files and environment configuration in place.
4. Start normally with the same database configuration. Startup applies supported older-schema upgrades and rejects newer unsupported schemas; see [Automatic schema upgrades and failures](#automatic-schema-upgrades-and-failures). If startup fails, keep the server stopped and preserve the files and error before troubleshooting.
5. Reload the browser and sign in using the Owner or Auditor credentials saved in the backup. Supported backups exclude saved login sessions, so restoration requires fresh sign-in even with persistence enabled; password changes made after the snapshot are undone. Check the startup database path, **Settings → System → Database Status**, familiar balances and transaction history, and, as Owner, pending proposals and Integration Secrets. If Owner setup unexpectedly appears, stop and check the restored file and configured path. Revoke any restored secrets that should no longer have access before resuming integration use.

Restoring replaces the saved installation state with the snapshot and loses changes made after it. Daily, full-installation CLI, and pre-migration backups contain financial data, User password hashes, recoverable integration secrets, and proposal state. Browser downloads are credential-free and require CLI password setup before sign-in; their integration key metadata cannot authenticate. Treat them as both financial data and credentials. An older backup can reactivate a secret revoked after that snapshot; it must be revoked again. Secrets require no separate encryption key. There is intentionally no restore wizard.

Manual downloads, daily backups, and pre-migration backups are distinct recovery copies. An application-only ZIP contains application files and no database. To restore from a full-installation package, extract its `finance.db` and use the same stopped-application procedure with the configured database path.

### Automatic daily backup

Before the first database write of each server-local day, the app saves a verified full snapshot in the `backups` folder beside the configured database. For `finance.db`, the filename is `finance-daily-YYYY-MM-DD.db`. Sign-ins, integration writes, and CLI changes can trigger the backup. The app retains the latest 30 daily copies. Every ledger, user, password hash, and integration credential is included. Keep these files private. After restoring one, sign in again in the browser.

If both backup attempts fail, the write can still complete. Signed-in Owners see a warning across the app, and the server logs record the failure. That day's pre-write snapshot is missed. A verified snapshot on a later day clears the warning.

## Portable application package

Create a complete portable snapshot from the repository directory:

```bat
packageWindows.bat --output D:\Packages
packageWindows.bat --no-db --output D:\Packages
```

```sh
./packageLinux.sh --output /srv/packages
./packageLinux.sh --no-db --output /srv/packages
```

Omit `--output` to use `packages`, or run either launcher with `--help` for details. By default, the generated ZIP contains the maintained application, documentation, tests, launchers, and a verified SQLite backup under one `No-Part-Finance` folder. Use `--no-db` for the public application-only ZIP. Both options are available in **Settings → System → Application Package**, through `GET /api/package`, or through `GET /api/package-no-db`, respectively.

Command-line packaging always selects `finance.db` beside `packageApplication.py`; it does not use `FINANCE_DATABASE_PATH`. If your installation uses a database override, use Settings → System → Application Package → Download with database to package that configured database.

On Windows, packaging errors can return exit code 0; check terminal errors and the reported `Archive:` path rather than relying on the exit status.

**Warning:** A default command-line database-included package contains the complete installation: all ledgers, Users, memberships, password hashes, integration secrets and states, financial and sharing Pending entries, and audit history. Original credentials continue to work subject to their existing access restrictions. This package contains financial data and recoverable credentials. Browser database downloads instead contain only the selected ledger and omit credentials. Store and transfer it accordingly. A package created with `--no-db` does not contain `finance.db`.

## Release verification — 2026-10-20

Version 26.10.24 verification uses guarded synthetic databases and fake SMTP for configuration, profile completion, registration and verification limits, expiry, session continuity/invalidation, concurrency, atomic audit rollback, migration preservation, and private-file packaging rules. Existing financial, sharing, integration, and export regression tests remain in place. Browser checks cover registration, leading-zero code entry, optional ledger creation/cancellation, existing-user migration, and phone-width containment. No real email delivery or real-data integration was used. iPhone Mail/Safari AutoFill detection remains unverified. The real installation is upgraded only through normal authorized startup.

Version 26.10.21 full unittest discovery ran 293 tests: 280 passed and 13 were skipped. A final 14-test ledger/security suite also passed, covering migration preservation and late-failure recovery, concurrent Auditor setup, known foreign IDs, database write guards, concurrent request isolation, current access/roles, integration states, audit attribution and rollback, cooldowns, last-login metadata, and standalone exports. All seven JavaScript checks initially skipped for unavailable PATH-based Node passed using the bundled verification runtime; no application dependency was added. The six real-data integration checks remained skipped, and verification used guarded synthetic temporary databases without opening the real financial database.

Browser verification against a temporary synthetic server exercised sign-in, Settings version, integration Disable/Enable presentation, the shared export-only checkbox and both download URLs, and desktop/390px sign-in footer placement without page overflow. Application packages were tested after extraction with temporary startup servers. Live server restart and its verified pre-migration backup are operational deployment steps, separate from these tests.

## Release verification — 2026-10-02

Version 26.10.2 verification used synthetic temporary databases and explicit temporary backup paths. Full unittest discovery ran 258 tests: 252 passed and six source-dependent historical snapshot tests were skipped. The final focused suite passed 22 tests, including forced migration rollback. Checks covered mixed Pending approvals, financial signs, retries and concurrent decisions, ledger moves and Simulator links, permissions/CSRF, schema preservation, documented requests, and packages with and without database fixtures. Narrow-screen browser checks exercised new entry, mixed review, saved corrections, editor safeguards, account selector pins, required-Template links and discarded drafts, and exact Settings version/history. Actual JavaScript handlers separately verified confirmation cancellation and validation guards because the browser tool stalled on native confirmation dialogs. JavaScript syntax checks passed. No real finance.db was initialized, migrated, or written.

Pending API verification at the unchanged version 26.10.2 ran 269 unittest tests: 263 passed and six historical-source tests were skipped. Synthetic temporary database and backup paths covered all-source Pending reads and updates, Owner/API version conflicts, concurrent saves and decisions, signs and zero-sum transfers, immutable retry and moved-event snapshots, pins and Simulator links, validation and rollback, authentication/revocation, restart persistence, published OpenAPI examples and response schemas, and existing packaging/startup behavior. No real finance.db was read, initialized, migrated, or written.

Public Release 6 verification used synthetic temporary databases only. Selected checks covered financial correctness, independent configuration, permissions, integrations, packaging, and startup. Actual application-only archives were inspected for database state and credentials, extracted into an isolated location, and exercised through server, command-line setup, and first-transaction tests with Python 3.12.14.

Browser and computer-use checks were excluded from the final verification scope because of tooling failures. Visual narrow-screen layout and keyboard usability were not verified. Linux startup was not executed. A fresh Windows launcher/dependency-bootstrap attempt did not complete; extracted application checks used the existing Python 3.12.14 environment. These limits are not passing results.

This verification does not declare the release ready for public distribution. The earlier pre-upgrade backup-failure defect is corrected with isolated failure-preservation tests. Public distribution and the external access-control/HTTPS hosting arrangement remain separate release decisions; normal application startup now uses Waitress.

## Tests

Persistent-login verification uses guarded synthetic databases for default/disabled/enabled configuration, fixed expiry, CSRF and role/access gates, logout and authentication-version revocation, concurrent requests, notification association, atomic identity/audit rollback, activity-write independence, sanitized backup/export restoration, and combined schema-30-to-31 recovery and earlier schema-31 backup compatibility. A real Linux test reuses the same browser cookie across two separate Waitress processes; Windows runtime persistence has not been independently exercised.

Waitress verification uses guarded synthetic databases and local HTTP fixtures for initial setup while serving, configured bindings and occupied-port failure, exact-peer proxy/IP/HTTPS behavior, the existing 1 MB request limit, resource cleanup, and real Linux Ctrl+C shutdown. An extracted application-only package verifies requirements, both launcher entry points, version output and command-line user management. Windows launcher contents and the shared shutdown path are checked, but Windows runtime execution has not been verified.

With the virtual environment active:

```sh
python -m unittest discover -s tests -v
```

Tests activate the in-process database guard by importing `tests` before application imports and use explicit temporary database and backup paths. Full discovery includes historical integration tests that may read the real `finance.db` only to create an isolated snapshot. Historical snapshot tests run only when `FINANCE_TEST_SOURCE_DATABASE` explicitly names a source. When a task forbids reading real financial data, leave that variable unset; full discovery skips those source-dependent tests and uses synthetic temporary fixtures. Never initialize, migrate, or write to the real database during testing.

The application has no Node.js build step. `finance.db`, raw legacy CSV data, virtual environments, and bytecode are excluded from version control.
