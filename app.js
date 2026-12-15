let accounts = [];
let categories = [];
let transactions = [];
let templates = [];
let templateTableSort = {column: "name", ascending: true};
let budget = null;
let simulator = null;
let simulatorDirtyRows = new Set();
let simulatorRecordingRowId = null;
let loadedSinkingFundDate = null;
let minimumHelperRequest = 0;
let utilizationHelperRequest = 0;
let transferHelperRequest = 0;
let notificationTimer = null;
let notificationRemainingMilliseconds = 0;
let notificationStartedAt = 0;
let simulatorSavePending = false;
let browserSession = null;
let dashboardRequestId = 0;
let dashboardCurrentDate = null;
let dashboardRefreshPromise = null;
let pendingCountPromise = null;
let visibleCheckTimer = null;
let lifecycleReady = false;
let knownPendingIds = null;
let pendingToastVisible = false;
let lastDashboard = null;
let lastDashboardQuery = null;
let cachedBalanceSnapshot = null;
let pendingDecisionBusy = false;
const pendingSummaryState = {all: {requestId: 0, signature: null}, selected: {requestId: 0, signature: null}};
const requestedPath = window.location.pathname;
const directEntryKind = {"/new-transaction": "transaction", "/new-transfer": "transfer"}[requestedPath];
const currentPath = directEntryKind ? "/" : requestedPath;

function localCalendarDate(currentDate = new Date()) {
  const year = currentDate.getFullYear();
  const month = String(currentDate.getMonth() + 1).padStart(2, "0");
  const day = String(currentDate.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

const today = localCalendarDate();
const periodUrlValues = {
  all: "all",
  thisMonth: "this-month",
  lastMonth: "last-month",
  thisQuarter: "this-quarter",
  lastQuarter: "last-quarter",
  yearToDate: "year-to-date",
  lastYear: "last-year",
  fiscalYearToDate: "fiscal-year-to-date",
  lastFiscalYear: "last-fiscal-year",
  last30Days: "last-30-days",
  custom: "custom",
};

function dollars(amountCents, signed = false) {
  const preferences = browserSession?.ledgerPreferences;
  const sign = amountCents < 0 ? "-" : signed && amountCents > 0 ? "+" : "";
  const number = (Math.abs(amountCents) / 100).toLocaleString(preferences?.locale || "en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const symbol = preferences?.currencySymbol || "$";
  return preferences?.currencyAfterAmount ? `${sign}${number}\u00a0${symbol.trim()}` : `${sign}${symbol}${number}`;
}

function friendlyCalendarDate(isoDate) {
  const match = String(isoDate ?? "").match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!match) return isoDate;
  const [, year, month, day] = match;
  const locale = browserSession?.ledgerPreferences?.locale || "en-US";
  if (locale !== "en-US") {
    const date = new Date(`${isoDate}T00:00:00Z`);
    if (Number.isNaN(date.getTime())) return isoDate;
    return date.toLocaleDateString(locale, {
      month: "short", day: "numeric", timeZone: "UTC",
      ...(Number(year) !== new Date().getFullYear() ? {year: "numeric"} : {}),
    });
  }
  const monthName = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][Number(month) - 1];
  if (!monthName) return isoDate;
  const result = `${monthName} ${Number(day)}`;
  return Number(year) === new Date().getFullYear() ? result : `${result}, ${year}`;
}

function submittedMoneyValue(rawValue) {
  return String(rawValue ?? "").trim();
}

let moneyKeyboardToolbar = null;
let moneyKeyboardInput = null;

function createMoneyKeyboardToolbar() {
  const toolbar = document.createElement("div");
  toolbar.id = "moneyKeyboardToolbar";
  toolbar.hidden = true;
  toolbar.setAttribute("role", "group");
  toolbar.setAttribute("aria-label", "Amount operators");
  if (typeof toolbar.showPopover === "function") toolbar.setAttribute("popover", "manual");
  toolbar.addEventListener("pointerdown", (event) => event.preventDefault());
  for (const [symbol, text, label] of [["-", "−", "Insert minus"], ["+", "+", "Insert plus"]]) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.viewControl = "";
    button.textContent = text;
    button.setAttribute("aria-label", label);
    button.addEventListener("click", () => {
      const input = moneyKeyboardInput;
      if (!input?.isConnected || input.matches(":disabled, [readonly]")) return;
      input.focus({preventScroll: true});
      input.setRangeText(symbol, input.selectionStart, input.selectionEnd, "end");
      input.dispatchEvent(new Event("input", {bubbles: true}));
    });
    toolbar.append(button);
  }
  return toolbar;
}

function positionMoneyKeyboardToolbar(revealInput = false) {
  const viewport = window.visualViewport;
  const active = document.activeElement;
  const editing = active?.matches('input[data-money-enhanced]:not(:disabled):not([readonly])');
  const toolbarFocused = moneyKeyboardToolbar?.contains(active);
  const input = editing ? active : toolbarFocused ? moneyKeyboardInput : null;
  const keyboardHeight = viewport ? document.documentElement.clientHeight - viewport.height * viewport.scale : 0;
  if (!input?.isConnected || !window.matchMedia("(pointer: coarse)").matches || keyboardHeight < 96) {
    moneyKeyboardInput = null;
    if (moneyKeyboardToolbar && !moneyKeyboardToolbar.hidden) {
      if (moneyKeyboardToolbar.hasAttribute("popover") && moneyKeyboardToolbar.matches(":popover-open")) moneyKeyboardToolbar.hidePopover();
      moneyKeyboardToolbar.hidden = true;
    }
    return;
  }

  const toolbar = moneyKeyboardToolbar ??= createMoneyKeyboardToolbar();
  const host = input.closest("dialog") || document.body;
  const opening = toolbar.hidden || input !== moneyKeyboardInput;
  moneyKeyboardInput = input;
  if (toolbar.parentElement !== host) host.append(toolbar);
  const edgeGap = 8;
  toolbar.style.left = `${viewport.offsetLeft + viewport.width / 2}px`;
  toolbar.style.top = `${viewport.offsetTop + viewport.height - edgeGap}px`;
  toolbar.hidden = false;
  if (toolbar.hasAttribute("popover") && !toolbar.matches(":popover-open")) toolbar.showPopover();
  if (opening || revealInput) {
    const field = input.getBoundingClientRect();
    const control = toolbar.getBoundingClientRect();
    const overlapsControl = field.right > control.left && field.left < control.right && field.bottom > control.top;
    if (overlapsControl || field.bottom > viewport.offsetTop + viewport.height) {
      input.scrollIntoView({block: "center", inline: "nearest"});
    }
  }
}

async function evaluateMoneyInput(input) {
  const form = input.closest("form");
  if (form?.pendingSubmissionBody || (input.dataset.pendingField && input.closest("tr")?.saving)) return;
  const requestId = Number(input.dataset.moneyRequestId || "0");
  const rawValue = input.value;
  if (!rawValue.trim()) return;
  try {
    const result = await api("/api/money/evaluate", {method: "POST", readOnly: true, body: JSON.stringify({expression: rawValue})});
    const dialog = input.closest("dialog");
    if (!input.isConnected || form?.pendingSubmissionBody || Number(input.dataset.moneyRequestId || "0") !== requestId || input.value !== rawValue || (dialog && !dialog.open)) return;
    input.value = result.inputValue;
    if (input.dataset.pendingField) input.dispatchEvent(new Event("change"));
  } catch (error) {
    if (!input.isConnected || form?.pendingSubmissionBody || Number(input.dataset.moneyRequestId || "0") !== requestId || input.value !== rawValue) return;
    if (input.dataset.pendingField) return; // Pending preview provides the row’s validation message.
    if (form && !form.closest("dialog:not([open])")) {
      let message = error.message;
      if (error.status === 400 && message.startsWith("Amount")) {
        if (input.id === "reimbursementAmount") message = "Reimbursement " + message;
        if (input.id === "suggestionRounding") message = "Rounding increment" + message.slice("Amount".length);
      }
      showFormError(form, {message, field: error.status === 400 ? input.dataset.errorField : null}, false);
    }
  }
}

function enhanceMoneyInputs(root = document) {
  const candidates = [];
  if (root.matches?.('input[inputmode="decimal"]')) candidates.push(root);
  if (root.querySelectorAll) candidates.push(...root.querySelectorAll('input[inputmode="decimal"]'));
  for (const input of candidates) {
    if (input.id === "utilizationWarning" || input.dataset.moneyEnhanced) continue;
    input.dataset.moneyEnhanced = "true";
    const wrapper = document.createElement("span");
    wrapper.className = "moneyInput";
    const prefix = document.createElement("span");
    prefix.className = "moneyInputPrefix";
    prefix.setAttribute("aria-hidden", "true");
    prefix.textContent = browserSession?.ledgerPreferences?.currencySymbol?.trim() || "$";
    input.before(wrapper);
    wrapper.append(prefix, input);
    input.addEventListener("input", () => { input.dataset.moneyRequestId = String(Number(input.dataset.moneyRequestId || "0") + 1); });
    input.addEventListener("focus", () => { input.dataset.moneyRequestId = String(Number(input.dataset.moneyRequestId || "0") + 1); });
    input.addEventListener("blur", () => evaluateMoneyInput(input));
  }
}

function sendNotification(message, options = {}) {
  if (typeof message !== "string" || !message) return;
  const notification = document.querySelector("#temporaryNotification");
  const closeButton = document.querySelector("#temporaryNotificationClose");
  // A Pending arrival remains actionable; routine save messages wait until it closes.
  if (pendingToastVisible && options.pending !== true) return;
  document.querySelector("#pendingNotificationAction").hidden = options.pending !== true;
  const seconds = Number(options.time);
  const time = Number.isFinite(seconds) && seconds > 0 ? seconds : 5;
  const color = ["green", "yellow", "red"].includes(options.color) ? options.color : "green";
  closeButton.hidden = options.hasCloseButton === false;
  document.querySelector("#temporaryNotificationMessage").textContent = message;
  notification.className = `temporaryNotification status${color[0].toUpperCase()}${color.slice(1)}`;
  notification.hidden = false;
  clearTimeout(notificationTimer);
  notificationRemainingMilliseconds = time * 1000;
  notificationStartedAt = 0;
  if (options.pending !== true) resumeNotificationTimer();
}

function closeNotification() {
  pendingToastVisible = false;
  clearTimeout(notificationTimer);
  const closeButton = document.querySelector("#temporaryNotificationClose");
  if (document.activeElement === closeButton) closeButton.blur();
  document.querySelector("#temporaryNotification").hidden = true;
}

function pauseNotificationTimer() {
  if (!notificationStartedAt) return;
  clearTimeout(notificationTimer);
  notificationRemainingMilliseconds -= Date.now() - notificationStartedAt;
  notificationStartedAt = 0;
}

function resumeNotificationTimer() {
  if (pendingToastVisible || document.querySelector("#temporaryNotification").hidden) return;
  notificationStartedAt = Date.now();
  notificationTimer = setTimeout(closeNotification, Math.max(1, notificationRemainingMilliseconds));
}

function friendlyAccountBalance(account, amountCents = account.balanceCents) {
  return account.accountClass === "credit"
    ? amountCents > 0 ? `${dollars(amountCents)} credit` : dollars(-amountCents)
    : dollars(amountCents);
}

async function ledgerNotification(action, accountIds) {
  try { await loadReferenceData(); }
  catch {
    sendNotification(`${action}\nBalances couldn’t refresh.`);
    return;
  }
  const lines = [action];
  for (const accountId of accountIds) {
    const account = accounts.find((item) => String(item.id) === String(accountId));
    if (account && account.accountClass !== "system") lines.push(`${account.name}: ${friendlyAccountBalance(account)}`);
  }
  sendNotification(lines.join("\n"));
}

async function loadSimulator(requestedPlanId = new URLSearchParams(location.search).get("plan"), preservedDrafts = []) {
  await loadReferenceData(); simulator = await api(`/api/simulator${requestedPlanId ? `?plan=${encodeURIComponent(requestedPlanId)}` : ""}`);
  if (simulator.plan && String(requestedPlanId || "") !== String(simulator.plan.id)) history.replaceState({}, "", ledgerUrl(`/simulator?plan=${simulator.plan.id}`));
  simulatorDirtyRows.clear(); renderSimulator(preservedDrafts);
}

function renderSimulator(preservedDrafts = []) {
  const hasPlan = Boolean(simulator.plan); document.querySelector("#simulatorPlanControls").hidden = !hasPlan;
  document.querySelector("#simulatorEmpty").hidden = hasPlan; document.querySelector("#simulatorWorkspace").hidden = !hasPlan;
  if (!hasPlan) return;
  const plan = simulator.plan; setOptions(document.querySelector("#simulatorPlanSelect"), simulator.plans.map((item) => ({id:item.id,name:`${friendlyCalendarDate(item.planDate)} — ${item.name}`,active:true})), null, plan.id);
  document.querySelector("#deleteExecutedSimulatorRowsButton").hidden = !plan.rows.some((row) => row.executed && !["live", "buffer"].includes(row.rowType));
  if (browserSession?.role === "auditor") { renderAuditorWorksheet(); renderSimulatorResults(); return; }
  const body = document.querySelector("#simulatorRows"); body.replaceChildren(); let previousRowType=null; for (const row of plan.rows) { const preserved=preservedDrafts.find((draft)=>draft.id===row.id);const displayed=preserved?{...row,...preserved.values,categoryId:preserved.categoryId}:row;appendSimulatorRow(displayed,previousRowType!==null&&previousRowType!==row.rowType,Boolean(preserved),row);previousRowType=row.rowType; } for(const draft of preservedDrafts.filter((item)=>item.id===null))appendSimulatorRow({...draft.values,categoryId:draft.categoryId},false,true);appendSimulatorRow(); renderSimulatorResults();
}

function appendPrintValue(control, text) {
  const printValue = document.createElement("span");
  printValue.className = "printOnly printValue";
  printValue.textContent = text;
  control.after(printValue);
}

function prepareSimulatorPrint() {
  const workspace = document.querySelector("#simulatorPage:not([hidden]) #simulatorWorkspace:not([hidden])");
  if (!workspace) return;
  document.querySelector("#simulatorPrintPlan").textContent = document.querySelector("#simulatorPlanSelect").selectedOptions[0]?.textContent || "";
  const rows = workspace.querySelectorAll("#simulatorRows tr:not(.hangingRow)");
  let hasDraft = false;
  for (const row of rows) {
    const unsaved = row.classList.contains("unsavedRow");
    if (unsaved) hasDraft = true;
    for (const control of row.querySelectorAll("select, input")) {
      const value = control.matches("select") ? control.selectedOptions[0]?.textContent : control.value;
      const currencyPrefix = control.parentElement.querySelector(".moneyInputPrefix")?.textContent || "";
      let printText = value ? currencyPrefix + value : "—";
      if (control.parentElement === row.cells[0]) {
        if (unsaved) printText += " (Unsaved)";
        if (row.classList.contains("simulatorExecutedRow")) printText += " (Executed)";
      }
      appendPrintValue(control, printText);
    }
  }
  document.querySelector("#simulatorPrintDraftNote").hidden = !hasDraft;
}

function simulatorSelect(rows, placeholder, value) { const select=document.createElement("select"); setOptions(select, rows, placeholder, value); return select; }
function simulatorAccountSelect(rows, placeholder, value) { const select=document.createElement("select"); setAccountOptions(select, rows, placeholder, value); return select; }
function simulatorDraftFromRow(row) {
  const rowType = row.cells[0].querySelector("select").value;
  const [first, second] = row.cells[2].querySelectorAll("select");
  return {
    rowType, selectedTemplateId: row.cells[1].querySelector("select")?.value || "",
    goalId: rowType === "goalAllocation" ? first?.value : null,
    fromAccountId: ["income", "goalAllocation"].includes(rowType) ? null : first?.value,
    toAccountId: rowType === "income" ? first?.value : second?.value,
    label: row.cells[3].querySelector("input")?.value,
    amountValue: row.cells[4].querySelector("input")?.value,
  };
}

function simulatorGoal(id) {
  return simulator?.savingsGoals?.goals.find((goal) => goal.id === id);
}

function simulatorGoalPicker(selectedGoalId, unavailable) {
  const picker = simulatorSelect([], unavailable ? "Goal unavailable" : "Select goal");
  picker.setAttribute("aria-label", "Savings goal");
  picker.className = "simulatorGoalPicker";
  for (const account of simulator.savingsGoals?.accounts ?? []) {
    const group = document.createElement("optgroup");
    group.label = account.accountName;
    for (const goal of simulator.savingsGoals.goals) {
      if (goal.accountId === account.accountId) option(group, goal.id, goal.name);
    }
    picker.append(group);
  }
  picker.value = simulatorGoal(selectedGoalId) ? selectedGoalId : "";
  let displayedOption = null;
  let goalName = "";
  function showSelectedAccount() {
    if (displayedOption) displayedOption.textContent = goalName;
    displayedOption = picker.value ? picker.selectedOptions[0] : null;
    if (displayedOption) {
      goalName = displayedOption.textContent;
      displayedOption.textContent = `${displayedOption.parentElement.label} › ${goalName}`;
    }
  }
  picker.addEventListener("change", showSelectedAccount);
  showSelectedAccount();
  return picker;
}
function activeSimulatorDirtyRows() {
  for (const row of simulatorDirtyRows) if (!row.isConnected || !row.classList.contains("unsavedRow")) simulatorDirtyRows.delete(row);
  return [...simulatorDirtyRows].filter((row) => !row.classList.contains("hangingRow"));
}
function preservedSimulatorDrafts(excludedRow = null) {
  return activeSimulatorDirtyRows().filter((row) => row !== excludedRow).map((row) => ({
    id: row.dataset.id || null,
    categoryId: row.dataset.categoryId || null,
    values: simulatorDraftFromRow(row)
  }));
}
function appendSimulatorRow(saved = {}, groupStart = false, dirty = false, originalSavedRow = null) {
  const hanging = !saved.id && !saved.rowType;
  const tr = document.createElement("tr");
  if (saved.id) tr.dataset.id = saved.id;
  else if (hanging) tr.classList.add("hangingRow");
  else tr.classList.add("unsavedRow");
  if (dirty) tr.classList.add("unsavedRow");
  if (saved.categoryId) tr.dataset.categoryId = saved.categoryId;
  if (groupStart) tr.classList.add("simulatorGroupStart");
  const originalSaved = {...(originalSavedRow || saved)};
  let previousKind = saved.rowType || "";
  let retainedTransferAmount = simulatorTransferAmount(saved) || saved.amountValue || "";
  const type = simulatorSelect([
    {id: "live", name: "Live balance", active: true},
    {id: "income", name: "Income", active: true},
    {id: "spend", name: "Spend", active: true},
    {id: "transfer", name: "Transfer", active: true},
    {id: "payoff", name: "Payoff", active: true},
    {id: "goalAllocation", name: "Goal Allocation", active: true},
    {id: "buffer", name: "Buffer", active: true},
  ], "Select type", saved.rowType);
  tr.insertCell().append(type);
  const templateCell = tr.insertCell(),
    accountCell = tr.insertCell(),
    labelCell = tr.insertCell(),
    amountCell = tr.insertCell(),
    actions = tr.insertCell();
  amountCell.className = "amount";
  const edit = actionButton("Edit", () => openSimulatorRowDialog(saved));
  if (saved.executed) {
    tr.classList.add("simulatorExecutedRow");
    type.disabled = true;
    templateCell.textContent = "—";
    accountCell.textContent = simulatorExecutedAccount(saved);
    labelCell.textContent = saved.label || "—";
    amountCell.textContent = dollars(saved.effectiveAmountCents || 0);
    actions.append(edit);
    bodyAppend(tr);
    return;
  }

  function rebuild() {
    const kind = type.value;
    for (const cell of [templateCell, accountCell, labelCell, amountCell]) cell.replaceChildren();
    if (!kind) return;
    buildTemplate(kind);
    const currentAccount = kind === "income" ? saved.toAccountId : saved.fromAccountId;
    const first = buildAccount(kind, currentAccount);
    const goalAllocation = kind === "goalAllocation";
    if (kind === "live") {
      labelCell.textContent = "—";
      const account = accounts.find((a) => String(a.id) === String(currentAccount));
      amountCell.textContent = account ? dollars(account.balanceCents) : "—";
    } else {
      const label = document.createElement("input");
      label.value = saved.label || (kind === "buffer" ? "Buffer" : "");
      label.setAttribute("aria-label", goalAllocation ? "Temporary note" : "Label");
      labelCell.append(label);
      if (goalAllocation) {
        first.addEventListener("change", () => { label.value = simulatorGoal(first.value)?.name || ""; });
      } else attachDescriptionTypeAhead(label);
      if (kind === "payoff") {
        amountCell.textContent = Number.isInteger(saved.effectiveAmountCents) ? dollars(saved.effectiveAmountCents) : "Calculated on save";
      } else {
        const amount = document.createElement("input");
        amount.inputMode = "decimal";
        amount.placeholder = "0.00";
        amount.value = saved.amountValue ?? (saved.amountCents ? (saved.amountCents / 100).toFixed(2) : "");
        amountCell.append(amount);
      }
    }
  }

  function buildTemplate(kind) {
    if (["income", "spend"].includes(kind)) {
      const compatible = activeTemplates().filter((item) => !item.categoryId || categories.find((c) => c.id === item.categoryId)?.reportingRole === (kind === "income" ? "income" : "expense"));
      const use = simulatorSelect(compatible, "None", saved.selectedTemplateId || "");
      const savedTemplate = templates.find((item) => item.id === saved.selectedTemplateId);
      if (savedTemplate && !use.value) {
        const unavailable = option(use, savedTemplate.id, `${savedTemplate.name} (unavailable)`);
        unavailable.disabled = true;
        use.value = savedTemplate.id;
      }
      use.className = "rowTemplate";
      templateCell.append(use);
      use.addEventListener("change", () => {
        const item = templates.find((x) => String(x.id) === String(use.value));
        if (item) {
          accountCell.querySelector("select").value = item.accountId || "";
          labelCell.querySelector("input").value = item.description || "";
          amountCell.querySelector("input").value = item.enteredAmountCents ? (item.enteredAmountCents / 100).toFixed(2) : "";
          if (item.categoryId) tr.dataset.categoryId = item.categoryId;
          else delete tr.dataset.categoryId;
        } else delete tr.dataset.categoryId;
        mark();
      });
    } else templateCell.textContent = "—";
  }

  function buildAccount(kind, currentAccount) {
    const allowed = accounts.filter((account) => {
      if (!account.active && (kind === "buffer" || String(account.id) !== String(currentAccount))) return false;
      if (["live", "payoff", "buffer"].includes(kind)) return account.accountClass === "cash";
      return kind === "transfer" || account.accountClass !== "system";
    });
    const goalAllocation = kind === "goalAllocation";
    const first = goalAllocation ? simulatorGoalPicker(saved.goalId, saved.goalUnavailable)
      : simulatorAccountSelect(allowed, "Select account", currentAccount);
    if (!goalAllocation) first.className = "fromAccount";
    accountCell.append(first);
    if (["transfer", "payoff"].includes(kind)) {
      const destinations = accounts.filter((a) => a.active || String(a.id) === String(saved.toAccountId)).filter((a) => kind !== "payoff" || a.accountClass === "credit");
      const second = simulatorAccountSelect(destinations, "Select account", saved.toAccountId);
      second.className = "toAccount";
      second.addEventListener("change", () => {
        const destination = accounts.find((account) => String(account.id) === String(second.value));
        const label = labelCell.querySelector("input");
        if (["credit", "cash"].includes(destination?.accountClass) && label) {
          label.value = destination.defaultTransferDescription;
          mark();
        }
      });
      const arrow = document.createElement("span");
      arrow.textContent = "→";
      arrow.setAttribute("aria-hidden", "true");
      const pair = document.createElement("div");
      pair.className = "simulatorAccountPair";
      pair.append(first, arrow, second);
      accountCell.replaceChildren(pair);
    }
    return first;
  }

  function mark(event) {
    if (type.value === "goalAllocation" && event?.target.closest("td") === labelCell) return;
    const use = templateCell.querySelector("select");
    if (use && event && (accountCell.contains(event.target) || labelCell.contains(event.target) || amountCell.contains(event.target))) {
      use.value = "";
    }
    simulatorDirtyRows.add(tr);
    tr.classList.add("unsavedRow");
    save.hidden = false;
    if (tr.dataset.id) cancel.hidden = false;
    if (typeof record !== "undefined") record.hidden = true;
  }
  tr.addEventListener("keydown", (event) => {
    if (!event.defaultPrevented && !event.isComposing && event.key === "Enter" && tr.dataset.id && tr.classList.contains("unsavedRow") && event.target.matches('input[type="text"], input:not([type]), input[type="number"], input[type="date"]')) {
      event.preventDefault();
      if (!simulatorSavePending) saveSimulatorWorksheetRow(tr);
    }
  });
  type.addEventListener("change", () => {
    const wasHanging = tr.classList.contains("hangingRow");
    const nextKind = type.value;
    const accountSelects = accountCell.querySelectorAll("select");
    const currentLabel = labelCell.querySelector("input")?.value || "";
    const currentAmount = amountCell.querySelector("input")?.value || "";
    const previousFrom = ["income", "goalAllocation"].includes(previousKind) ? null : accountSelects[0]?.value;
    const previousTo = previousKind === "income" ? accountSelects[0]?.value : ["transfer", "payoff"].includes(previousKind) ? accountSelects[1]?.value : null;
    if (previousKind === "transfer") retainedTransferAmount = currentAmount || retainedTransferAmount;
    const fixedTypes = ["income", "spend", "transfer", "buffer"];
    const preserveFixedFields = fixedTypes.includes(previousKind) && fixedTypes.includes(nextKind);
    const preservePaymentFields = ["transfer", "payoff"].includes(previousKind) && ["transfer", "payoff"].includes(nextKind);
    const nextSaved = {
      id: saved.id
    };
    if (["live", "spend", "transfer", "payoff", "buffer"].includes(nextKind) && previousFrom) nextSaved.fromAccountId = previousFrom;
    if (["income", "transfer", "payoff"].includes(nextKind) && previousTo) nextSaved.toAccountId = previousTo;
    if (preserveFixedFields || preservePaymentFields) nextSaved.label = currentLabel;
    if (preserveFixedFields) nextSaved.amountValue = currentAmount;
    if (preservePaymentFields) nextSaved.amountValue = nextKind === "transfer" ? retainedTransferAmount : "";
    tr.classList.remove("hangingRow");
    saved = nextSaved;
    previousKind = nextKind;
    delete tr.dataset.categoryId;
    rebuild();
    mark();
    if (wasHanging) {
      actions.append(save, " ", remove);
      appendSimulatorRow();
    }
  });
  tr.addEventListener("input", mark);
  tr.addEventListener("change", mark);
  rebuild();
  const save = actionButton("Save Row", () => saveSimulatorWorksheetRow(tr));
  save.hidden = Boolean(saved.id) && !dirty;
  const cancel = actionButton("Cancel Changes", () => {
    simulatorDirtyRows.delete(tr);
    tr.classList.remove("unsavedRow");
    saved = {...originalSaved};
    previousKind = saved.rowType || "";
    retainedTransferAmount = simulatorTransferAmount(saved);
    type.value = saved.rowType || "";
    if (saved.categoryId) tr.dataset.categoryId = saved.categoryId;
    else delete tr.dataset.categoryId;
    rebuild();
    save.hidden = true;
    cancel.hidden = true;
    updateRecordButton();
    record.hidden = false;
  });
  cancel.hidden = !dirty;
  const remove = actionButton("Delete", () => deleteSimulatorWorksheetRow(tr), "destructiveButton");
  const record = actionButton("", () => recordSimulatorRow(saved), "positiveAction");
  function updateRecordButton() {
    record.textContent = saved.rowType === "goalAllocation" ? "+ Allocate money"
      : ["income", "spend"].includes(saved.rowType) ? "+ Transaction" : "+ Transfer";
    record.disabled = saved.rowType === "goalAllocation" && !simulatorGoal(saved.goalId);
  }
  updateRecordButton();
  record.hidden = dirty;
  if (!hanging) {
    actions.append(save, " ");
    if (saved.id) actions.append(cancel, " ");
    if (saved.id && !["live", "buffer"].includes(saved.rowType)) actions.append(record, " ", edit);
    else if (saved.id) actions.append(edit);
    else actions.append(remove);
  }
  if (dirty || (!saved.id && saved.rowType)) simulatorDirtyRows.add(tr);
  bodyAppend(tr);

  function bodyAppend(row) {
    const body = document.querySelector("#simulatorRows"),
      composer = body.querySelector(".hangingRow");
    if (composer && row !== composer) body.insertBefore(row, composer);
    else body.append(row);
  }
}

function actionButton(label, action, className = "") {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.className = className;
  button.addEventListener("click", action);
  return button;
}

function simulatorTransferAmount(row) {
  if (row.rowType === "transfer" && row.amountCents) return (row.amountCents / 100).toFixed(2);
  if (row.rowType === "payoff" && row.effectiveAmountCents !== undefined) return (row.effectiveAmountCents / 100).toFixed(2);
  return "";
}

function simulatorExecutedAccount(row) {
  if (row.rowType === "goalAllocation") return row.goalAccountName || "Goal unavailable";
  const name = (id) => accounts.find((account) => String(account.id) === String(id))?.name || "—";
  if (["transfer", "payoff"].includes(row.rowType)) return `${name(row.fromAccountId)} → ${name(row.toAccountId)}`;
  return name(row.rowType === "income" ? row.toAccountId : row.fromAccountId);
}

function recordSimulatorRow(row) {
  if (row.rowType === "goalAllocation") {
    openSimulatorSavingsAllocation(row);
    return;
  }
  simulatorRecordingRowId = row.id;
  if (["income", "spend"].includes(row.rowType)) {
    newTransaction().then(() => {
      document.querySelector("#transactionAccount").value = row.rowType === "income" ? row.toAccountId : row.fromAccountId;
      document.querySelector("#transactionDescription").value = row.label || "";
      document.querySelector("#transactionCategory").value = row.rowType === "income" ? (simulator.reimbursementCategoryId || "") : (row.categoryId || "");
      document.querySelector("#transactionAmount").value = ((row.effectiveAmountCents || row.amountCents) / 100).toFixed(2);
    });
  } else {
    newTransfer();
    document.querySelector("#transferFromAccount").value = row.fromAccountId;
    document.querySelector("#transferToAccount").value = row.toAccountId;
    document.querySelector("#transferAmount").value = (row.effectiveAmountCents / 100).toFixed(2);
    document.querySelector("#transferDescription").value = row.label || "Transfer";
    updateTransferPresentation(false);
  }
}
async function openSimulatorSavingsAllocation(row) {
  const planId = simulator.plan.id;
  try {
    const snapshot = await api("/api/savings-goals");
    if (currentPath !== "/simulator" || simulator?.plan?.id !== planId ||
        document.querySelector("#savingsGoalAllocationDialog").open) return;
    const goal = snapshot.goals.find((item) => item.id === row.goalId);
    if (!goal) {
      await loadSimulator(planId, preservedSimulatorDrafts());
      return;
    }
    openSavingsAllocation(goal, snapshot.accounts.find((account) => account.accountId === goal.accountId),
      {planId, rowId: row.id, amount: row.amountValue});
  } catch (error) { sendNotification(error.message, "error"); }
}

function openSimulatorRowDialog(row) {
  const form = document.querySelector("#simulatorRowForm");
  form.reset();
  form.dataset.rowType = row.rowType;
  const summary = document.querySelector("#simulatorRowSummary");
  summary.replaceChildren();
  const accountName = (id) => accounts.find((item) => String(item.id) === String(id))?.name || "—";
  const details = [
    ["Type", row.rowType === "goalAllocation" ? "Goal Allocation"
      : row.rowType === "live" ? "Live balance" : row.rowType[0].toUpperCase() + row.rowType.slice(1)],
    ["Status", row.executed ? "Executed" : "Planned"]
  ];
  if (row.rowType === "goalAllocation") details.push(["Account", row.goalAccountName || "Goal unavailable"]);
  else if (row.rowType === "income") details.push(["Account", accountName(row.toAccountId)]);
  else if (["transfer", "payoff"].includes(row.rowType)) details.push(["From Account", accountName(row.fromAccountId)], ["To Account", accountName(row.toAccountId)]);
  else details.push(["Account", accountName(row.fromAccountId)]);
  if (row.label) details.push(["Label", row.label]);
  if (row.rowType !== "live") details.push(["Amount", dollars(row.effectiveAmountCents || row.amountCents || 0)]);
  if (row.executedTransactionId) details.push(["Source", row.linkedTransferId ? "Linked ledger transfer" : "Linked ledger transaction"]);
  for (const [name, value] of details) {
    const wrapper = document.createElement("div"),
      term = document.createElement("dt"),
      description = document.createElement("dd");
    term.textContent = name;
    description.textContent = value;
    wrapper.append(term, description);
    summary.append(wrapper);
  }
  form.dataset.hasLinkedLedger = row.executedTransactionId ? "true" : "false";
  const planningOnly = ["live", "buffer", "goalAllocation"].includes(row.rowType);
  document.querySelector("#simulatorEditRowId").value = row.id;
  document.querySelector("#simulatorExecuted").checked = Boolean(row.executed);
  document.querySelector("#simulatorExecutedLabel").hidden = planningOnly;
  document.querySelector("#simulatorExecutedHelp").hidden = planningOnly;
  document.querySelector("#simulatorExecuted").disabled = Boolean(row.executedTransactionId);
  document.querySelector("#saveSimulatorExecution").hidden = planningOnly || Boolean(row.executedTransactionId);
  document.querySelector("#simulatorManualExecutionMessage").hidden = !(row.executed && !row.executedTransactionId && row.rowType !== "goalAllocation");
  const duplicate = document.querySelector("#duplicateSimulatorRowButton");
  duplicate.hidden = row.rowType === "live";
  duplicate.onclick = () => {
    appendSimulatorRow({
      rowType: row.rowType,
      fromAccountId: row.fromAccountId,
      toAccountId: row.toAccountId,
      label: row.label,
      amountValue: row.amountValue ?? ((row.effectiveAmountCents || row.amountCents || 0) / 100).toFixed(2),
      categoryId: row.categoryId,
      goalId: row.goalId,
      goalUnavailable: row.goalUnavailable
    });
    document.querySelector("#simulatorRowDialog").close();
  };
  const linked = document.querySelector("#editLinkedSimulatorTransaction");
  linked.hidden = !row.executedTransactionId;
  linked.onclick = () => {
    document.querySelector("#simulatorRowDialog").close();
    if (row.linkedTransferId) {
      editTransfer(row.linkedTransferId).then(() => document.querySelector("#transferForm").dataset.simulatorLinked = "true");
    } else {
      editOrdinaryTransaction({
        ...row,
        id: row.executedTransactionId,
        date: row.linkedDate,
        accountId: row.rowType === "income" ? row.toAccountId : row.fromAccountId,
        description: row.label,
        enteredAmountCents: row.effectiveAmountCents,
        pinned: 0,
        transferId: null
      });
      document.querySelector("#transactionForm").dataset.simulatorLinked = "true";
    }
  };
  openDialog(document.querySelector("#simulatorRowDialog"), form);
}
async function saveSimulatorExecutionState(event) {
  event.preventDefault();
  const rowId = document.querySelector("#simulatorEditRowId").value;
  const row = simulator.plan.rows.find((item) => String(item.id) === String(rowId));
  const executed = document.querySelector("#simulatorExecuted").checked;
  if (row.executed && !row.executedTransactionId && !executed && !confirm("Simulator has no linked ledger transaction. Returning this row to Planned may double-count money if you recorded the activity elsewhere. Continue?")) return;
  await api(`/api/simulator/plans/${simulator.plan.id}/rows/${rowId}/execution`, {
    method: "PATCH",
    body: JSON.stringify({
      executed
    })
  });
  document.querySelector("#simulatorRowDialog").close();
  await loadSimulator(simulator.plan.id);
}

async function saveSimulatorWorksheetRow(row) {
  if (simulatorSavePending) return;
  simulatorSavePending = true;
  const {rowType, fromAccountId, toAccountId, goalId, selectedTemplateId, label, amountValue} = simulatorDraftFromRow(row);
  const payload = {rowType, fromAccountId, toAccountId, goalId, selectedTemplateId,
    categoryId: row.dataset.categoryId || null, label: rowType === "goalAllocation" ? undefined : label, amount: amountValue};
  const preservedDrafts = preservedSimulatorDrafts(row);
  try {
    await api(`/api/simulator/plans/${simulator.plan.id}/rows${row.dataset.id?`/${row.dataset.id}`:""}`, {
      method: row.dataset.id ? "PATCH" : "POST",
      body: JSON.stringify(payload)
    });
    await loadSimulator(simulator.plan.id, preservedDrafts);
  } catch (error) {
    window.alert(error.message);
  } finally {
    simulatorSavePending = false;
  }
}
async function deleteSimulatorWorksheetRow(row) {
  if (!row.dataset.id) {
    row.remove();
    simulatorDirtyRows.delete(row);
    return;
  }
  if (!confirm("Permanently delete this worksheet row?")) return;
  const preservedDrafts = preservedSimulatorDrafts(row);
  await api(`/api/simulator/plans/${simulator.plan.id}/rows/${row.dataset.id}`, {
    method: "DELETE"
  });
  await loadSimulator(simulator.plan.id, preservedDrafts);
}
function statusBadge(status, utilization = false) {
  const badge = document.createElement("span");
  badge.className = `utilizationBadge utilization${status.state[0].toUpperCase()}${status.state.slice(1)}`;
  badge.textContent = status.label;
  badge.setAttribute("aria-label", status.accessibleLabel || status.label + (utilization ? " projected utilization" : ""));
  return badge;
}
function renderSimulatorResults() {
  const p = simulator.plan,
    t = p.totals;
  document.querySelector("#simulatorStartingCash").textContent = dollars(t.startingCashCents);
  document.querySelector("#simulatorIncomeTotal").textContent = dollars(t.plannedIncomeCents);
  document.querySelector("#simulatorSpendingTotal").textContent = dollars(t.plannedSpendingCents);
  document.querySelector("#simulatorTransferTotal").textContent = dollars(t.transfersPaymentsCents);
  document.querySelector("#simulatorSavingsGoalsTotal").textContent = dollars(t.savingsGoalsCents ?? 0);
  document.querySelector("#simulatorUnallocated").textContent = dollars(t.unallocatedMoneyCents);
  const excludeBuffer = document.querySelector("#excludeBufferFromProjectedBalances").checked;
  const body = document.querySelector("#simulatorResultRows");
  body.replaceChildren();
  for (const a of p.results) {
    const row = body.insertRow();
    if (a.accountClass === "credit") row.classList.add("creditResultRow");
    const name = row.insertCell();
    const accountName = a.name + (a.active ? "" : " (archived)");
    if (a.projectedGoals?.length) {
      const lines = appendSavingsAccountDisclosure(row, a.id, accountName,
        expandedSimulatorSavingsAccounts, "simulatorSavingsAccountDetails");
      for (const goal of a.projectedGoals) {
        const target = goal.targetCents == null ? " · Target unavailable" : ` of ${dollars(goal.targetCents)}`;
        appendSavingsDetailLine(lines, goal.name, dollars(goal.projectedSavedCents) + target,
          goal.outsideLimits ? "simulatorSavingsViolation" : "");
      }
      appendSavingsDetailLine(lines, "Unassigned", dollars(a.projectedUnassignedCents),
        a.projectedUnassignedCents < 0 ? "simulatorSavingsViolation" : "");
    } else name.append(accountName);
    if (a.minimumStatus) name.append(" ", statusBadge(a.minimumStatus));
    if (a.projectedUtilization) name.append(" ", statusBadge(a.projectedUtilization, true));
    const displayedProjectedBalanceCents = excludeBuffer && a.accountClass === "cash" ? a.projectedBalanceCents - a.bufferCents : a.projectedBalanceCents;
    const balance = row.insertCell();
    balance.textContent = friendlyAccountBalance(a, displayedProjectedBalanceCents);
    balance.className = "amount";
  }
}
function openSimulatorPlanDialog(mode = "new") {
  const form = document.querySelector("#simulatorPlanDialogForm");
  form.reset();
  const editing = mode === "edit",
    duplicating = mode === "duplicate";
  document.querySelector("#simulatorPlanDialogTitle").textContent = editing ? "Edit Plan" : duplicating ? "Duplicate Plan" : "New Plan";
  document.querySelector("#simulatorPlanSubmitButton").textContent = editing ? "Save" : "Create Plan";
  document.querySelector("#simulatorDuplicateSource").value = duplicating ? simulator.plan.id : "";
  document.querySelector("#simulatorEditPlanId").value = editing ? simulator.plan.id : "";
  document.querySelector("#simulatorDialogDate").value = editing ? simulator.plan.planDate : today;
  document.querySelector("#simulatorDialogName").value = editing ? simulator.plan.name : "";
  document.querySelector("#deleteSimulatorPlanButton").hidden = !editing;
  openDialog(document.querySelector("#simulatorPlanDialog"), form);
}
async function createSimulatorPlanFromDialog(event) {
  event.preventDefault();
  const form = event.currentTarget,
    editPlanId = document.querySelector("#simulatorEditPlanId").value,
    preservedDrafts = editPlanId ? preservedSimulatorDrafts() : [];
  const payload = {
    name: document.querySelector("#simulatorDialogName").value,
    planDate: document.querySelector("#simulatorDialogDate").value
  };
  try {
    if (editPlanId) {
      await api(`/api/simulator/plans/${editPlanId}`, {
        method: "PATCH",
        body: JSON.stringify(payload)
      });
      document.querySelector("#simulatorPlanDialog").close();
      await loadSimulator(editPlanId, preservedDrafts);
      return;
    }
    payload.duplicatePlanId = document.querySelector("#simulatorDuplicateSource").value || null;
    const result = await api("/api/simulator/plans", {
      method: "POST",
      body: JSON.stringify(payload)
    });
    document.querySelector("#simulatorPlanDialog").close();
    const nextUrl = new URL(window.location.href);
    nextUrl.searchParams.set("plan", result.id);
    history.pushState({}, "", `${nextUrl.pathname}${nextUrl.search}${nextUrl.hash}`);
    await loadSimulator();
  } catch (error) {
    showFormError(form, error);
  }
}
async function removeSimulatorPlan() {
  const form = document.querySelector("#simulatorPlanDialogForm"),
    plan = simulator.plan;
  if (!confirm(`Permanently delete plan "${plan.name}"? Type the plan name in the next prompt to confirm.`)) return;
  if (prompt("Enter the plan name to confirm deletion:") !== plan.name) return;
  try {
    await api(`/api/simulator/plans/${plan.id}`, {
      method: "DELETE"
    });
    document.querySelector("#simulatorPlanDialog").close();
    await loadSimulator();
  } catch (error) {
    showFormError(form, error);
  }
}
async function removeExecutedSimulatorRows() {
  const plan = simulator.plan,
    executedCount = plan.rows.filter((row) => row.executed && !["live", "buffer"].includes(row.rowType)).length;
  if (!executedCount) return;
  const message = `Delete ${executedCount} executed ${executedCount===1?"row":"rows"} from "${plan.name}"?\n\nLinked transactions and transfers will remain in the ledger.\nThis cannot be undone.`;
  if (!confirm(message)) return;
  const preservedDrafts = preservedSimulatorDrafts();
  try {
    await api(`/api/simulator/plans/${plan.id}/executed-rows`, {
      method: "DELETE",
      body: JSON.stringify({
        expectedCount: executedCount
      })
    });
    await loadSimulator(plan.id, preservedDrafts);
  } catch (error) {
    window.alert(error.message);
  }
}
function warnSimulatorUnsaved(event){if(activeSimulatorDirtyRows().length){event.preventDefault();event.returnValue="";}}

async function api(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  if (offlineMode && (method !== "GET" || !offlineRecovery)) throw new Error("Offline: this action requires a connection");
  let response;
  const {background, readOnly, retried, ...requestOptions} = options;
  const isWrite = method !== "GET" && !readOnly;
  try { response = await fetch(path, {...requestOptions, headers: {"Content-Type": "application/json", ...(background === true ? {"X-Background-Request": "true"} : {}), ...(browserSession ? {"X-CSRF-Token": browserSession.csrfToken} : {}), ...((browserSession?.ledgerId || new URL(location.href).searchParams.get("ledger")) ? {"X-Ledger-ID": browserSession?.ledgerId || new URL(location.href).searchParams.get("ledger")} : {}), ...options.headers}}); }
  catch {
    if (lifecycleReady && !offlineRecovery) await enterOffline().catch(() => {});
    const error = new Error(isWrite ? "Result unconfirmed. Check before retrying." : "Can’t connect. Try again.");
    error.code = "connection";
    error.unconfirmed = isWrite;
    throw error;
  }
  const backupStatus = response.headers?.get("X-Daily-Backup-Failed");
  if (backupStatus) {
    const warning = document.getElementById("dailyBackupWarning");
    if (warning) warning.hidden = backupStatus !== "true";
  }
  const result = await response.json().catch(() => null);
  if (!isWrite && !retried && result?.code === "browserRecordsChanged") return api(path, {...options, retried: true});
  if (!response.ok || !result) {
    const unavailable = isWrite ? "Result unconfirmed. Check before retrying." : "Couldn’t load. Try again.";
    const serverMessage = typeof result?.error === "string" ? result.error : "";
    let message = serverMessage || "Couldn’t complete this request.";
    if (response.status === 413) message = "This request is too large.";
    else if (response.status === 401) message = serverMessage || "Sign in again.";
    else if (response.status === 403) message = serverMessage.startsWith("CSRF") ? "Your form expired. Reload to continue." : serverMessage || "You don’t have access.";
    else if (!result || response.status >= 500) message = unavailable;
    const error = new Error(message);
    error.status = response.status;
    error.unconfirmed = isWrite && (response.ok || response.status >= 500);
    for (const key of ["field", "code", "rows", "rowId"]) error[key] = result?.[key];
    if (response.status === 401 || response.status === 403) {
      try { await OfflineFinance.clear(browserSession?.userId, response.status === 401 ? null : browserSession?.ledgerId); } catch {}
      clearCachedDashboardBalances();
      // Cached snapshots never bypass a real authentication/access denial.
      if (offlineMode || path === "/api/session" || response.status === 401) location.assign("/sign-in");
    }
    throw error;
  }
  return result;
}

async function loadDescriptionSuggestions(typed) {
  const query = new URLSearchParams({q: typed});
  const response = await fetch(ledgerUrl(`/api/description-suggestions?${query}`), {
    headers: {"X-Background-Request": "true"},
  });
  return response.ok ? response.json() : [];
}

let descriptionListId = 0;
let repositionDescriptionList = null;
let finishDescriptionPress = null;
const descriptionSuggestionClosers = new WeakMap();

function repositionOpenDescriptionList(event) {
  if (!event.target?.matches?.(".descriptionSuggestions")) repositionDescriptionList?.();
}

function positionFloatingPanel(panel, trigger, {alignEnd = false, documentPositioned = false} = {}) {
  const anchor = trigger.getBoundingClientRect();
  const clip = trigger.closest(".tableWrap, dialog")?.getBoundingClientRect() ?? anchor;
  const viewport = window.visualViewport;
  // Top-layer suggestion popovers use document coordinates so they move with the field
  // when the keyboard pans the page. Measure the origin in the same coordinates as the field.
  const panelBounds = documentPositioned ? panel.getBoundingClientRect() : null;
  const originLeft = panelBounds ? panelBounds.left - (parseFloat(panel.style.left) || 0) : 0;
  const originTop = panelBounds ? panelBounds.top - (parseFloat(panel.style.top) || 0) : 0;
  const viewportLeft = documentPositioned ? (viewport?.pageLeft ?? window.scrollX) + originLeft : (viewport?.offsetLeft ?? 0);
  const viewportTop = documentPositioned ? (viewport?.pageTop ?? window.scrollY) + originTop : (viewport?.offsetTop ?? 0);
  const margin = 8;
  const left = viewportLeft + margin;
  const top = viewportTop + margin;
  const right = left + (viewport?.width ?? document.documentElement.clientWidth) - 2 * margin;
  const bottom = top + (viewport?.height ?? document.documentElement.clientHeight) - 2 * margin;
  if (anchor.right <= Math.max(left, clip.left) || anchor.left >= Math.min(right, clip.right)
      || anchor.bottom <= Math.max(top, clip.top) || anchor.top >= Math.min(bottom, clip.bottom)) return false;
  const scroll = panel.scrollTop;
  if (alignEnd) panel.style.width = "";
  const width = Math.min(alignEnd ? panel.getBoundingClientRect().width : anchor.width, right - left);
  const start = alignEnd ? anchor.right - width : anchor.left;
  panel.style.width = `${width}px`;
  panel.style.left = `${Math.max(left, Math.min(start, right - width)) - originLeft}px`;
  panel.style.maxHeight = "";
  const preferredHeight = panel.getBoundingClientRect().height;
  const below = bottom - anchor.bottom, above = anchor.top - top;
  const openAbove = below < preferredHeight && above > below;
  const height = Math.min(preferredHeight, Math.max(0, openAbove ? above : below));
  panel.style.maxHeight = `${height}px`;
  panel.style.top = `${(openAbove ? anchor.top - height : anchor.bottom) - originTop}px`;
  panel.scrollTop = scroll;
  return height > 0;
}

function closeFormDescriptionSuggestions(event) {
  for (const input of event.currentTarget.querySelectorAll('.descriptionTypeAhead input[aria-expanded="true"]')) {
    descriptionSuggestionClosers.get(input)?.();
  }
}

function attachDescriptionTypeAhead(input, loadSuggestions = loadDescriptionSuggestions) {
  let field = input.closest(".descriptionTypeAhead");
  if (!field) {
    field = document.createElement("div");
    field.className = "descriptionTypeAhead";
    input.before(field);
    field.append(input);
  }
  const list = document.createElement("ul");
  list.id = input.id ? `${input.id}-suggestions` : `description-suggestions-${++descriptionListId}`;
  list.className = "descriptionSuggestions";
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", "Description suggestions");
  list.hidden = true;
  field.append(list);
  const dialog = input.closest("dialog");
  const floating = Boolean(dialog || input.closest("td"));
  const nativePopover = floating && typeof list.showPopover === "function";
  if (floating) list.classList.add("floatingDescriptionSuggestions");
  if (nativePopover) list.setAttribute("popover", "manual");

  input.autocomplete = "off";
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", list.id);
  input.setAttribute("aria-expanded", "false");
  let options = [];
  let activeIndex = -1;
  let pendingSearch = 0;
  let searchRevision = 0;
  let pressingOption = null;
  let deferredSuggestions = null;

  function highlight(index, scroll = false) {
    activeIndex = index;
    for (const [position, option] of Array.from(list.children).entries()) {
      option.setAttribute("aria-selected", String(position === index));
    }
    if (index === -1) {
      input.removeAttribute("aria-activedescendant");
      return;
    }
    const option = list.children[index];
    input.setAttribute("aria-activedescendant", option.id);
    if (!scroll) return;
    if (!floating) {
      option.scrollIntoView({block: "nearest"});
      return;
    }
    const optionBounds = option.getBoundingClientRect(), menuBounds = list.getBoundingClientRect();
    if (optionBounds.top < menuBounds.top) list.scrollTop += optionBounds.top - menuBounds.top;
    else if (optionBounds.bottom > menuBounds.bottom) list.scrollTop += optionBounds.bottom - menuBounds.bottom;
  }

  function positionFloatingSuggestions() {
    if (!input.isConnected || document.activeElement !== input || !positionFloatingPanel(list, input, {documentPositioned: nativePopover})) hideSuggestions();
  }

  function hideSuggestions() {
    clearTimeout(pendingSearch);
    searchRevision += 1;
    options = [];
    pressingOption = null;
    deferredSuggestions = null;
    if (finishDescriptionPress === finishPress) finishDescriptionPress = null;
    if (repositionDescriptionList === positionFloatingSuggestions) repositionDescriptionList = null;
    if (nativePopover && list.matches(":popover-open")) list.hidePopover();
    list.replaceChildren();
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    highlight(-1);
  }

  function showOptions(typed, suggestions) {
    options = [typed, ...suggestions];
    list.replaceChildren(...options.map((description, index) => {
      const option = document.createElement("li");
      option.id = `${list.id}-${index}`;
      option.dataset.descriptionIndex = index;
      option.setAttribute("role", "option");
      option.textContent = index === 0 ? `Use “${typed}”` : description;
      return option;
    }));
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    if (floating) {
      // Keep suggestions visible over scrollable dialogs and tables.
      if (nativePopover && !list.matches(":popover-open")) list.showPopover();
      repositionDescriptionList = positionFloatingSuggestions;
      positionFloatingSuggestions();
    }
    highlight(activeIndex);
  }

  function search() {
    hideSuggestions();
    const typed = input.value;
    if (!typed.trim()) return;
    showOptions(typed, []);
    if (typed.trim().length < 2) return;
    const revision = searchRevision;
    pendingSearch = setTimeout(async () => {
      if (document.activeElement !== input || input.value !== typed) return;
      try {
        const suggestions = await loadSuggestions(typed);
        if (revision === searchRevision && input.value === typed && document.activeElement === input) {
          const matches = suggestions.slice(0, 4);
          if (pressingOption === null) showOptions(typed, matches);
          else deferredSuggestions = {typed, matches};
        }
      } catch {
        // Suggestions are optional and the user's text is already available.
      }
    }, 120);
  }

  function choose(index) {
    const description = options[index];
    if (description !== input.value) {
      input.value = description;
      input.dispatchEvent(new Event("input", {bubbles: true}));
    }
    hideSuggestions();
  }

  input.addEventListener("input", (event) => {
    if (event.isComposing) hideSuggestions();
    else search();
  });
  input.addEventListener("compositionend", search);
  input.addEventListener("blur", hideSuggestions);
  // Dynamic table rows share the form and dialog listeners without retaining removed inputs.
  descriptionSuggestionClosers.set(input, hideSuggestions);
  input.form?.addEventListener("reset", closeFormDescriptionSuggestions);
  dialog?.addEventListener("close", closeFormDescriptionSuggestions);

  list.addEventListener("pointerdown", (event) => {
    if (!event.target.closest("[data-description-index]")) return;
    pressingOption = event.pointerId;
    finishDescriptionPress = finishPress;
    event.preventDefault();
  });
  const finishPress = (event) => {
    if (pressingOption !== event.pointerId) return;
    // Let the browser dispatch the row's click before changing the list.
    requestAnimationFrame(() => {
      if (pressingOption !== event.pointerId) return;
      pressingOption = null;
      if (finishDescriptionPress === finishPress) finishDescriptionPress = null;
      if (deferredSuggestions) {
        const {typed, matches} = deferredSuggestions;
        deferredSuggestions = null;
        showOptions(typed, matches);
      }
    });
  };
  list.addEventListener("click", (event) => {
    const option = event.target.closest("[data-description-index]");
    if (option) choose(Number(option.dataset.descriptionIndex));
  });
  input.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (list.hidden) search();
      if (list.hidden) return;
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      const start = activeIndex === -1 && step === -1 ? 0 : activeIndex;
      highlight((start + step + options.length) % options.length, true);
    } else if (event.key === "Enter" && activeIndex >= 0) {
      event.preventDefault();
      choose(activeIndex);
    } else if (event.key === "Escape" && !list.hidden) {
      event.preventDefault();
      hideSuggestions();
    }
  });
}

function option(select, value, label) {
  const item = document.createElement("option");
  item.value = value;
  item.textContent = label;
  select.append(item);
  return item;
}

function setOptions(select, rows, placeholder, currentValue = "") {
  select.replaceChildren();
  if (placeholder !== null) option(select, "", placeholder);
  for (const row of rows) {
    const item = option(select, row.id, row.name + (row.active ? "" : " (archived)"));
    if (row.accountClass) item.dataset.accountClass = row.accountClass;
    if (row.accountSubtype) item.dataset.accountSubtype = row.accountSubtype;
  }
  select.value = currentValue ?? "";
}

function setAccountOptions(select, rows, placeholder, currentValue = "", operational = true) {
  select.replaceChildren();
  if (placeholder !== null) option(select, "", placeholder);
  const accountClasses = new Set(rows.map((account) => account.accountClass));
  const hasPins = operational && rows.some((account) => account.pinnedForSelection && account.active && account.accountClass !== "system");
  const grouped = accountClasses.size > 1 || hasPins;
  for (const [accountClass, label] of [["pinned", "Pinned"], ["cash", "Cash"], ["credit", "Credit Cards and Loans"], ["system", "System"]]) {
    const classRows = rows.filter((account) => {
      const pinned = hasPins && account.pinnedForSelection && account.active && account.accountClass !== "system";
      return accountClass === "pinned" ? pinned : !pinned && account.accountClass === accountClass;
    });
    if (accountClass === "pinned") classRows.sort((left, right) => left.selectorOrder - right.selectorOrder);
    if (!classRows.length) continue;
    const parent = grouped ? document.createElement("optgroup") : select;
    if (grouped) parent.label = label;
    for (const account of classRows) {
      const item = option(parent, account.id, account.name + (account.active ? "" : " (archived)"));
      item.dataset.accountClass = account.accountClass;
      if (account.accountSubtype) item.dataset.accountSubtype = account.accountSubtype;
    }
    if (grouped) select.append(parent);
  }
  select.value = currentValue ?? "";
}

function setMixedCategoryOptions(select, rows, placeholder, currentValue = "") {
  select.replaceChildren();
  if (placeholder !== null) option(select, "", placeholder);
  const categoryNames = new Map(categories.map((category) => [category.id, category.name]));
  for (const [role, label] of [["expense", "Expense"], ["income", "Income"]]) {
    const roleRows = rows.filter((category) => category.reportingRole === role);
    if (!roleRows.length) continue;
    const group = document.createElement("optgroup");
    group.label = label;
    for (const category of roleRows) {
      const parentName = categoryNames.get(category.parentCategoryId);
      const categoryLabel = `${parentName ? `${parentName} › ` : ""}${category.name}${category.active ? "" : " (archived)"}`;
      option(group, category.id, categoryLabel);
    }
    select.append(group);
  }
  select.value = currentValue ?? "";
}

function clearInvalidField(control) {
  control.removeAttribute("data-server-invalid");
  control.removeAttribute("aria-invalid");
  control.removeAttribute("aria-errormessage");
}

function markInvalidField(control, status) {
  if (!control) return;
  control.dataset.serverInvalid = "";
  control.setAttribute("aria-invalid", "true");
  control.setAttribute("aria-errormessage", status.id);
}

function showFormError(form, error, focus = true) {
  const status = form.querySelector(".formError");
  if (!status) return;
  status.textContent = error.message;
  for (const control of form.querySelectorAll("[data-server-invalid]")) {
    if (control.getAttribute("aria-errormessage") === status.id) clearInvalidField(control);
  }
  if (!error.field) return;
  const control = form.querySelector(`[data-error-field="${error.field}"]`);
  status.id ||= `${form.id}-error`;
  markInvalidField(control, status);
  if (focus) control?.focus();
}

function openDialog(dialog, form) {
  showFormError(form, {message: ""});
  for (const control of form.querySelectorAll("[data-server-invalid]")) clearInvalidField(control);
  enhanceMoneyInputs(form);
  const heading = dialog.querySelector("h2");
  heading.tabIndex = -1;
  heading.autofocus = true;
  dialog.showModal();
}

function updateEntryGoalSelect(id, accountId, direction, goals, {progress = false} = {}) {
  const select = document.getElementById(id);
  const matching = goals.filter((goal) => String(goal.accountId) === accountId);
  const automatic = direction ? matching.find((goal) => direction > 0 ? goal.autoIncoming : goal.coverShortfalls) : null;
  const visible = matching.length > 0;
  const sameAccount = select.goalAccount === accountId;
  const retained = sameAccount && select.goalChoiceExplicit ? select.value : null;
  select.goalAccount = accountId;
  select.goalAutomation = Boolean(automatic);
  select.closest("label").hidden = !visible;
  select.replaceChildren();
  const progressText = (goal) => goal.targetCents == null ? `${dollars(goal.savedCents)} saved, target unavailable`
    : `${dollars(goal.savedCents)} of ${dollars(goal.targetCents)}`;
  if (automatic && visible) option(select, "automatic", `Automatic (${automatic.name}${progress ? `, ${progressText(automatic)}` : ""})`);
  option(select, "unassigned", "Unassigned");
  if (visible) {
    for (const goal of [...matching].sort((left, right) => left.name.localeCompare(right.name, undefined, {sensitivity: "base"}) || String(left.id).localeCompare(String(right.id), undefined, {numeric: true}))) {
      option(select, goal.id, progress ? `${goal.name} (${progressText(goal)})` : goal.name);
    }
  }
  select.goalChoiceExplicit = Boolean(visible && retained !== null && [...select.options].some((item) => item.value === retained));
  if (select.goalChoiceExplicit) select.value = retained;
}

function entryGoalChoice(id, form) {
  const select = document.getElementById(id);
  if (select.closest("label").hidden || !select.goalChoiceExplicit) return null;
  if (select.value === "unassigned") return select.goalAutomation ? "unassigned" : null;
  const goal = form.postingGoals?.find((item) => String(item.id) === String(select.value));
  return goal ? {goalId: goal.id, goalRevision: goal.revision} : null;
}

function refreshEntryGoalChoices(form) {
  const goals = form.postingGoals || [];
  const editing = Boolean(document.getElementById(form.id === "transferForm" ? "transferId" : "transactionId").value);
  const account = (id) => document.getElementById(id).value;
  if (form.id === "transferForm") {
    const releasableGoals = editing ? [] : goals.filter((goal) => goal.savedCents > 0);
    updateEntryGoalSelect("transferFromGoal", account("transferFromAccount"), -1, releasableGoals, {progress: true});
    updateEntryGoalSelect("transferToGoal", account("transferToAccount"), 1, editing ? [] : goals, {progress: true});
  } else {
    const category = categories.find((item) => item.id === account("transactionCategory"));
    const direction = category ? (category.reportingRole === "expense" ? -1 : 1) * (form.postingAmountSign ?? 1) : 0;
    updateEntryGoalSelect("transactionGoal", account("transactionAccount"), direction, editing ? [] : goals);
    updateEntryGoalSelect("reimbursementGoal", account("reimbursementAccount"), 1, editing || !form.querySelector("#alsoLogReimbursement").checked ? [] : goals);
  }
  updatePendingEntryAvailability();
}

async function loadEntryGoals(form) {
  const requestId = Symbol();
  form.postingGoalRequest = requestId;
  form.postingGoals = [];
  form.postingGoalsLoading = true;
  form.postingAmountSign = 1;
  for (const select of form.querySelectorAll("select[id$='Goal']")) select.goalChoiceExplicit = false;
  refreshEntryGoalChoices(form);
  const button = form.querySelector('[type="submit"]');
  button.disabled = true;
  try {
    const summary = await api("/api/savings-goals");
    if (form.postingGoalRequest !== requestId || !form.closest("dialog").open) return;
    form.postingGoals = summary.goals;
    form.postingGoalsLoading = false;
    button.disabled = false;
    refreshEntryGoalChoices(form);
    if (form.id === "transactionForm") await updateEntryGoalDirection(form);
  } catch (error) {
    if (form.postingGoalRequest === requestId && form.closest("dialog").open) showFormError(form, error);
  }
}

async function updateEntryGoalDirection(form) {
  if (!form.postingGoals?.length || document.querySelector("#transactionId").value) return;
  const amount = document.querySelector("#transactionAmount").value;
  if (!amount.trim()) return;
  const request = form.postingGoalRequest;
  const result = await api("/api/money/evaluate", {method: "POST", readOnly: true, body: JSON.stringify({expression: amount})}).catch(() => null);
  if (request !== form.postingGoalRequest || document.querySelector("#transactionAmount").value !== amount || !result) return;
  form.postingAmountSign = result.amountCents < 0 ? -1 : 1;
  refreshEntryGoalChoices(form);
}

async function loadReferenceData({budgetEditor = false} = {}) {
  const templatePath = budgetEditor ? "/api/templates?forBudgetEditor=true" : "/api/templates";
  [accounts, categories, templates] = await Promise.all([api("/api/accounts"), api("/api/categories"), api(templatePath)]);
  updateEntryGuidance();
}

function updateEntryGuidance() {
  // Use the same backend metadata and existing selectors as ordinary creation.
  // External, archived Accounts, and nonselectable Categories are not prerequisites.
  const accountMissing = activeAccountsWith().length === 0;
  const categoryMissing = selectableCategoriesWith().length === 0;
  for (const message of document.querySelectorAll("[data-entry-account-needed]")) message.hidden = !accountMissing;
  for (const message of document.querySelectorAll("[data-entry-category-needed]")) message.hidden = !categoryMissing;
  for (const message of document.querySelectorAll("[data-auditor-guidance]")) message.hidden = browserSession?.role !== "auditor";
  document.querySelector("#setupEmptyState").hidden = !accountMissing && !categoryMissing;
  document.querySelector("#transactionSetupHelp").hidden = Boolean(document.querySelector("#transactionId").value) || (!accountMissing && !categoryMissing);
}

function activeAccountsWith(currentId = null) {
  return accounts.filter((account) => account.accountClass !== "system" && (account.active || String(account.id) === String(currentId)));
}

function transferAccountsWith(currentId = null) {
  return accounts.filter((account) => account.active || String(account.id) === String(currentId));
}

function selectableCategoriesWith(currentId = null) {
  return categories.filter((category) => !category.hasChildren && (category.active || String(category.id) === String(currentId)));
}

function activeTemplates() {
  return templates.filter((template) => template.active
    && (!template.accountId || accounts.some((account) => account.id === template.accountId && account.active))
    && (!template.categoryId || categories.some((category) => category.id === template.categoryId && category.active && !category.hasChildren)));
}

async function refreshDailyPage() {
  await loadReferenceData();
  if (currentPath === "/") await loadDashboard();
  if (currentPath === "/transactions") {
    await initializeDashboardPeriods(false, true);
    renderReferenceSelectors();
    await loadTransactions();
  }
  if (currentPath === "/budget") await loadBudget();
  if (currentPath === "/simulator") await loadSimulator(simulator?.plan?.id);
}

async function refreshAfterSave(refresh, message = "Saved. Page couldn’t refresh.") {
  try { await refresh(); }
  catch { sendNotification(message); }
}

function renderReferenceSelectors() {
  setAccountOptions(document.querySelector("#accountFilter"), accounts, "All accounts", "", false);
  setMixedCategoryOptions(document.querySelector("#categoryFilter"), categories, "All categories");
}

function urlKey(name) {
  return name.toLowerCase().trim().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

function restoreReferenceFilter(select, records, reference, label) {
  select.querySelector('[data-invalid-reference]')?.remove();
  if (reference === null) { select.value = ""; return ""; }
  // Old slugs contain no colon. Resolve them only when identity is unambiguous.
  const matches = reference.startsWith("id:")
    ? records.filter((record) => `id:${record.id}` === reference)
    : records.filter((record) => urlKey(record.name) === reference);
  if (matches.length === 1) { select.value = String(matches[0].id); return ""; }
  const option = document.createElement("option");
  option.value = "invalid";
  option.dataset.invalidReference = reference;
  option.textContent = `Invalid ${label.toLowerCase()} filter`;
  select.append(option);
  select.value = option.value;
  return `${label} filter is ${matches.length > 1 ? "ambiguous" : "invalid or unavailable"}. Choose another ${label.toLowerCase()} or clear the filter.`;
}

function periodFromUrl(rawPeriod) {
  if (rawPeriod?.startsWith("month:")) return rawPeriod;
  return Object.keys(periodUrlValues).find((period) => periodUrlValues[period] === rawPeriod) || "last30Days";
}

function restoreTransactionFiltersFromUrl() {
  const urlFilters = new URLSearchParams(window.location.search);
  const period = periodFromUrl(urlFilters.get("period"));
  const periodSelect = document.querySelector("#periodFilter");
  periodSelect.querySelector("[data-linked-period]")?.remove();
  periodSelect.value = period;
  const linkedPeriodLabel = period === "lastYear" ? "Last Year" : fiscalPeriodLabels[period];
  if (periodSelect.value !== period && linkedPeriodLabel) {
    const before = periodSelect.querySelector('option[value="last30Days"]');
    const linkedPeriod = periodSelect.insertBefore(option(periodSelect, period, linkedPeriodLabel), before);
    linkedPeriod.dataset.linkedPeriod = "";
    periodSelect.value = period;
  }
  const custom = period === "custom";
  document.querySelector("#transactionCustomDates").hidden = !custom;
  document.querySelector("#startDateFilter").disabled = !custom;
  document.querySelector("#endDateFilter").disabled = !custom;
  document.querySelector("#startDateFilter").value = urlFilters.get("start") || "";
  document.querySelector("#endDateFilter").value = urlFilters.get("end") || "";
  const filterErrors = [
    restoreReferenceFilter(document.querySelector("#accountFilter"), accounts, urlFilters.get("account"), "Account"),
    restoreReferenceFilter(document.querySelector("#categoryFilter"), categories, urlFilters.get("category"), "Category"),
  ];
  document.querySelector("#descriptionFilter").value = urlFilters.get("search") || "";
  document.querySelector("#typeFilter").value = ["transactions", "transfers"].includes(urlFilters.get("type")) ? urlFilters.get("type") : "all";
  const rawAmountMode = urlFilters.get("amountMode");
  const amountMode = rawAmountMode || "any";
  const amountModeSelect = document.querySelector("#amountModeFilter");
  amountModeSelect.querySelector('[data-invalid-option]')?.remove();
  if (!["any", "exact", "lessThan", "greaterThan", "between", "withinDollar"].includes(amountMode)) {
    const invalidOption = document.createElement("option");
    invalidOption.value = amountMode;
    invalidOption.textContent = `Invalid mode: ${amountMode}`;
    invalidOption.dataset.invalidOption = "true";
    amountModeSelect.append(invalidOption);
  }
  amountModeSelect.value = amountMode;
  document.querySelector("#amountFilter").value = urlFilters.get("amount") || "";
  document.querySelector("#amountMinFilter").value = urlFilters.get("amountMin") || "";
  document.querySelector("#amountMaxFilter").value = urlFilters.get("amountMax") || "";
  updateAmountFilterPresentation();
  return filterErrors.filter(Boolean).join(" ");
}

function updateAmountFilterPresentation() {
  const mode = document.querySelector("#amountModeFilter").value;
  const active = mode !== "any";
  const between = mode === "between";
  document.querySelector("#amountFilterValues").hidden = !active;
  document.querySelector("#amountFilterSingleLabel").hidden = !active || between;
  document.querySelector("#amountFilterMinimumLabel").hidden = !between;
  document.querySelector("#amountFilterMaximumLabel").hidden = !between;
}

function transactionFilterUrlFromForm() {
  const urlFilters = new URLSearchParams();
  const period = document.querySelector("#periodFilter").value;
  urlFilters.set("period", periodUrlValues[period] || period);
  if (period === "custom") {
    const start = document.querySelector("#startDateFilter").value;
    const end = document.querySelector("#endDateFilter").value;
    if (start) urlFilters.set("start", start);
    if (end) urlFilters.set("end", end);
  }
  const account = accounts.find((item) => String(item.id) === String(document.querySelector("#accountFilter").value));
  const category = categories.find((item) => String(item.id) === String(document.querySelector("#categoryFilter").value));
  const search = document.querySelector("#descriptionFilter").value.trim();
  if (account) urlFilters.set("account", `id:${account.id}`);
  if (category) urlFilters.set("category", `id:${category.id}`);
  // Applying another control must not silently discard an unresolved URL filter.
  for (const [field, parameter] of [["#accountFilter", "account"], ["#categoryFilter", "category"]]) {
    const invalidReference = document.querySelector(field).selectedOptions[0]?.dataset.invalidReference;
    if (invalidReference !== undefined) urlFilters.set(parameter, invalidReference);
  }
  if (search) urlFilters.set("search", search);
  if (document.querySelector("#typeFilter").value !== "all") urlFilters.set("type", document.querySelector("#typeFilter").value);
  const amountMode = document.querySelector("#amountModeFilter").value;
  if (amountMode !== "any") {
    urlFilters.set("amountMode", amountMode);
    if (amountMode === "between") {
      urlFilters.set("amountMin", document.querySelector("#amountMinFilter").value.trim());
      urlFilters.set("amountMax", document.querySelector("#amountMaxFilter").value.trim());
    } else {
      urlFilters.set("amount", document.querySelector("#amountFilter").value.trim());
    }
  }
  const currentFilters = new URLSearchParams(window.location.search);
  if (currentFilters.get("sort")) urlFilters.set("sort", currentFilters.get("sort"));
  if (currentFilters.get("direction")) urlFilters.set("direction", currentFilters.get("direction"));
  const query = urlFilters.toString();
  return `/transactions${query ? `?${query}` : ""}`;
}

async function loadTransactions() {
  let filterSearch = window.location.search;
  const outputButtons = document.querySelectorAll("#transactionOutputActions button");
  const urlFilters = new URLSearchParams(filterSearch);
  const periodControl = document.querySelector("#periodFilter");
  const linkedPeriod = urlFilters.get("period");
  let periodError = "";
  if (linkedPeriod?.startsWith("month:") && ![...periodControl.options].some((item) => item.value === linkedPeriod)) {
    try {
      const range = await api(`/api/dashboard?${new URLSearchParams({period: linkedPeriod})}`);
      if (window.location.search !== filterSearch) return;
      urlFilters.set("period", "custom");
      urlFilters.set("start", range.periodStart);
      urlFilters.set("end", range.periodEnd);
      window.history.replaceState({}, "", ledgerUrl(`/transactions?${urlFilters}${window.location.hash}`));
      filterSearch = window.location.search;
    } catch (error) {
      if (window.location.search !== filterSearch) return;
      periodError = error.message;
    }
  }
  const legacyFilters = new URLSearchParams();
  for (const [key, records] of [["account", accounts], ["category", categories]]) {
    const reference = urlFilters.get(key);
    if (/^id:[1-9]\d*$/.test(reference) && !records.some((record) => `id:${record.id}` === reference)) {
      legacyFilters.set(key, reference.slice(3));
    }
  }
  if (legacyFilters.size) {
    try {
      const converted = await api(`/api/transaction-filter-records?${legacyFilters}`);
      if (window.location.search !== filterSearch) return;
      for (const [key, id] of Object.entries(converted)) if (id) urlFilters.set(key, `id:${id}`);
      history.replaceState({}, "", ledgerUrl(`/transactions?${urlFilters}${location.hash}`));
      filterSearch = window.location.search;
    } catch {
      if (window.location.search !== filterSearch) return;
    }
  }
  const filterError = restoreTransactionFiltersFromUrl();
  const query = new URLSearchParams();
  const period = periodControl.value;
  query.set("period", period);
  if (period === "custom") {
    query.set("startDate", urlFilters.get("start") || "");
    query.set("endDate", urlFilters.get("end") || "");
  }
  for (const [field, parameter] of [["#accountFilter", "accountId"], ["#categoryFilter", "categoryId"], ["#descriptionFilter", "description"]]) {
    const value = document.querySelector(field).value;
    if (value) query.set(parameter, value);
  }
  query.set("sort", urlFilters.get("sort") || "date");
  query.set("direction", urlFilters.get("direction") || "desc");
  query.set("type", document.querySelector("#typeFilter").value);
  query.set("includeSummary", "true");
  const amountMode = document.querySelector("#amountModeFilter").value;
  if (amountMode !== "any") {
    query.set("amountMode", amountMode);
    if (amountMode === "between") {
      query.set("amountMin", document.querySelector("#amountMinFilter").value);
      query.set("amountMax", document.querySelector("#amountMaxFilter").value);
    } else query.set("amount", document.querySelector("#amountFilter").value);
  }
  const extraFilters = [query.has("accountId"), query.has("categoryId"), query.get("type") !== "all", amountMode !== "any"];
  const extraCount = extraFilters.filter(Boolean).length;
  const periodLabel = period === "all" ? "All time" : periodControl.selectedOptions[0]?.textContent;
  document.getElementById("transactionFiltersSummary").textContent = [periodLabel, extraCount ? `${extraCount} more` : ""].filter(Boolean).join(" · ");
  try {
    if (periodError || filterError) throw new Error(periodError || filterError);
    const result = await api(`/api/transactions?${query}`);
    if (window.location.search !== filterSearch) return;
    transactions = result.transactions;
    document.querySelector("#transactionExpenseTotal").textContent = dollars(result.summary.expenseCents);
    document.querySelector("#transactionIncomeTotal").textContent = dollars(result.summary.incomeCents);
    document.querySelector("#transactionTransferTotal").textContent = dollars(result.summary.transferPaymentCents);
  } catch (error) {
    if (window.location.search !== filterSearch) return;
    transactions = [];
    for (const button of outputButtons) button.disabled = true;
    const body = document.querySelector("#transactionRows");
    closeTransactionActionsIn(body);
    body.replaceChildren();
    for (const id of ["#transactionExpenseTotal", "#transactionIncomeTotal", "#transactionTransferTotal"]) document.querySelector(id).textContent = "—";
    document.querySelector("#transactionStatus").textContent = error.message;
    return;
  }
  const body = document.querySelector("#transactionRows");
  closeTransactionActionsIn(body);
  body.replaceChildren();
  for (const transaction of transactions) {
    const row = body.insertRow();
    for (const value of [friendlyCalendarDate(transaction.date), transaction.accountName, transaction.description, transaction.categoryName || "—"]) {
      row.insertCell().textContent = value;
    }
    const amountCell = row.insertCell();
    amountCell.className = "amount";
    amountCell.textContent = dollars(transaction.displayAmountCents ?? transaction.amountCents, !transaction.categoryId && !transaction.combinedTransfer);
    appendTransactionActions(row.insertCell(), transaction);
  }
  document.querySelector("#transactionStatus").textContent = `${transactions.length} transaction${transactions.length === 1 ? "" : "s"}`;
  for (const button of document.querySelectorAll("[data-sort]")) {
    const active = button.dataset.sort === query.get("sort");
    button.textContent = button.dataset.sort[0].toUpperCase() + button.dataset.sort.slice(1) + (active ? ` ${query.get("direction") === "asc" ? "▲" : "▼"}` : "");
  }
  for (const button of outputButtons) button.disabled = false;
  return true;
}

function transactionCsv(rows) {
  function csvText(value) {
    const text = value ?? "";
    // Quoting alone does not keep spreadsheet apps from interpreting a text cell as a formula.
    const literal = /^(?:[\t\r\n]|\s*[=+\-@＝＋－＠])/u.test(text) ? "'" + text : text;
    return '"' + literal.replaceAll('"', '""') + '"';
  }

  const lines = ["Date,Account,Description,Category,Amount"];
  for (const transaction of rows) {
    const textFields = [transaction.date, transaction.accountName, transaction.description, transaction.categoryName];
    const amountCents = transaction.displayAmountCents ?? transaction.amountCents;
    const magnitude = Math.abs(amountCents);
    const amount = `${amountCents < 0 ? "-" : ""}${Math.trunc(magnitude / 100)}.${String(magnitude % 100).padStart(2, "0")}`;
    lines.push([...textFields.map(csvText), amount].join(","));
  }
  return lines.join("\r\n") + "\r\n";
}

function exportTransactionsCsv() {
  const file = new Blob(["\uFEFF", transactionCsv(transactions)], {type: "text/csv;charset=utf-8"});
  const url = URL.createObjectURL(file);
  const download = document.createElement("a");
  download.href = url;
  download.download = "transactions.csv";
  document.body.append(download);
  download.click();
  download.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function duplicateTransaction(transaction) {
  if (!transaction.transferId) {
    await newTransaction();
    document.querySelector("#transactionAccount").value=transaction.accountId;
    document.querySelector("#transactionDescription").value=transaction.description;
    document.querySelector("#transactionCategory").value=transaction.categoryId;
    document.querySelector("#transactionAmount").value = (transaction.enteredAmountCents/100).toFixed(2);
    document.querySelector("#transactionPinned").checked=false;
    return;
  }
  try {
    const transfer=await api(`/api/transfers/${transaction.transferId}`);
    const eligible=accounts.some((item)=>item.id===transfer.fromAccountId&&item.active)&&accounts.some((item)=>item.id===transfer.toAccountId&&item.active);
    if(!eligible)return;
    newTransfer();
    document.querySelector("#transferFromAccount").value=transfer.fromAccountId;
    document.querySelector("#transferToAccount").value=transfer.toAccountId;
    document.querySelector("#transferAmount").value = (transfer.amountCents/100).toFixed(2);
    document.querySelector("#transferDescription").value=transfer.description;
    updateTransferPresentation(false);
  } catch (error) { sendNotification(error.message, {color: "red"}); }
}

async function openSendToSimulator(transaction) {
  const form = document.querySelector("#sendToSimulatorForm");
  form.reset();
  showFormError(form, new Error(""));
  const query = transaction.transferId
    ? `transferId=${encodeURIComponent(transaction.transferId)}`
    : `transactionId=${encodeURIComponent(transaction.id)}`;
  try {
    const result = await api(`/api/simulator/send-preview?${query}`);
    document.querySelector("#sendSimulatorTransactionId").value = transaction.transferId ? "" : transaction.id;
    document.querySelector("#sendSimulatorTransferId").value = transaction.transferId || "";
    setOptions(document.querySelector("#sendSimulatorPlan"), result.plans.map((plan) => ({...plan, name:`${friendlyCalendarDate(plan.planDate)} — ${plan.name}`, active:true})), "Select plan");
    const preview = document.querySelector("#sendSimulatorPreview");
    preview.replaceChildren();
    const details = [["Type", result.preview.rowTypeLabel]];
    if (result.preview.rowType === "transfer") details.push(["From Account", result.preview.fromAccountName], ["To Account", result.preview.toAccountName]);
    else details.push(["Account", result.preview.accountName]);
    details.push(["Label", result.preview.label]);
    if (result.preview.categoryName) details.push(["Category", result.preview.categoryName]);
    details.push(["Amount", dollars(result.preview.amountCents)]);
    for (const [name, value] of details) {
      const wrapper=document.createElement("div"),term=document.createElement("dt"),description=document.createElement("dd");
      term.textContent=name;description.textContent=value;wrapper.append(term,description);preview.append(wrapper);
    }
    openDialog(document.querySelector("#sendToSimulatorDialog"), form);
  } catch (error) { sendNotification(error.message, {color: "red"}); }
}

async function sendToSimulator(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = {
    planId: document.querySelector("#sendSimulatorPlan").value,
    transactionId: document.querySelector("#sendSimulatorTransactionId").value || null,
    transferId: document.querySelector("#sendSimulatorTransferId").value || null,
  };
  try {
    const result = await api("/api/simulator/send", {method:"POST", body:JSON.stringify(payload)});
    document.querySelector("#sendToSimulatorDialog").close();
    sendNotification(`Sent — Added to ${result.planName}.`);
  } catch (error) { showFormError(form, error); }
}

async function sortTransactions(event) {
  const selectedSort = event.currentTarget.dataset.sort;
  const urlFilters = new URLSearchParams(window.location.search);
  const currentSort = urlFilters.get("sort");
  const firstDirection = ["date", "amount"].includes(selectedSort) ? "desc" : "asc";
  const direction = currentSort === selectedSort ? urlFilters.get("direction") === "asc" ? "desc" : "asc" : firstDirection;
  urlFilters.set("sort", selectedSort); urlFilters.set("direction", direction);
  window.history.pushState({}, "", `/transactions?${urlFilters}`);
  await loadTransactions();
}

function setTransactionFiltersExpanded(expanded) {
  const toggle = document.getElementById("transactionFiltersToggle");
  toggle.setAttribute("aria-expanded", String(expanded));
  toggle.textContent = expanded ? "Hide filters" : "Show filters";
  if (!expanded && document.activeElement?.closest("[data-extra-transaction-filter]")?.getClientRects().length === 0) toggle.focus();
}

async function applyTransactionFilterForm(event) {
  event.preventDefault();
  window.history.pushState({}, "", ledgerUrl(transactionFilterUrlFromForm()));
  if (await loadTransactions()) setTransactionFiltersExpanded(false);
}

async function refreshTemplateSuggestions(preferredTemplateId = null) {
  const select = document.querySelector("#transactionTemplate");
  const selectedDate = document.querySelector("#transactionDate").value;
  if (!selectedDate) return;
  const suggestion = await api(`/api/budget/template-suggestions?date=${encodeURIComponent(selectedDate)}`);
  const availableTemplates = activeTemplates();
  const linkedIds = new Set(suggestion.linkedTemplateIds);
  const suggestedIds = new Set(suggestion.suggestedTemplateIds);
  const suggested = availableTemplates.filter((template) => suggestedIds.has(template.id));
  const normal = availableTemplates.filter((template) => !linkedIds.has(template.id));
  const outsideWindow = availableTemplates.filter((template) => linkedIds.has(template.id) && !suggestedIds.has(template.id));
  select.replaceChildren(); option(select, "", "None");
  const appendGroup = (label, rows, includeReason = false) => {
    if (!rows.length) return;
    const group = document.createElement("optgroup"); group.label = label;
    for (const template of rows) {
      const reason = includeReason ? suggestion.suggestionReasons[String(template.id)] : null;
      option(group, template.id, reason ? `${template.name} (${reason})` : template.name);
    }
    select.append(group);
  };
  appendGroup("Suggested", suggested, true);
  appendGroup("Templates", normal);
  if (document.querySelector("#showAllTemplates").checked) appendGroup("Other planned templates", outsideWindow);
  document.querySelector("#showAllTemplatesLabel").hidden = outsideWindow.length === 0;
  if (preferredTemplateId !== null) select.value = String(preferredTemplateId);
}

function showTransactionCategoryError(message = "") {
  const category = document.querySelector("#transactionCategory");
  if (message) category.setAttribute("aria-invalid", "true");
  else category.removeAttribute("aria-invalid");
  document.querySelector("#transactionCategoryError").textContent = message;
}

async function newTransaction(preferredTemplateId = null) {
  const form = document.querySelector("#transactionForm");
  form.reset();
  document.querySelector("#transactionId").value = "";
  configurePendingEntry("Transaction", false);
  updateEntryGuidance();
  form.dataset.previousAccountId = "";
  form.dataset.simulatorLinked = "false";
  document.querySelector("#deleteTransactionButton").hidden = true;
  document.querySelector("#transactionDate").value = localCalendarDate();
  document.querySelector("#transactionDialogTitle").textContent = "New Transaction";
  setAccountOptions(document.querySelector("#transactionAccount"), activeAccountsWith(), "Select account");
  const category = document.querySelector("#transactionCategory");
  category.required = true;
  setMixedCategoryOptions(category, selectableCategoriesWith(), "Select category");
  showTransactionCategoryError();
  setOptions(document.querySelector("#transactionTemplate"), [], "None");
  document.querySelector("#showAllTemplatesLabel").hidden = false;
  setAccountOptions(document.querySelector("#reimbursementAccount"), activeAccountsWith(), "Select account");
  updateReimbursementAvailability();
  document.querySelector("#transactionAmountHint").textContent = "Enter regular expenses and income as positive amounts. Use a negative amount for a refund or an income reversal.";
  openDialog(document.querySelector("#transactionDialog"), form);
  loadEntryGoals(form);
  if (preferredTemplateId !== null) document.querySelector("#showAllTemplates").checked = true;
  try {
    await refreshTemplateSuggestions(preferredTemplateId);
    if (preferredTemplateId !== null) document.querySelector("#transactionTemplate").dispatchEvent(new Event("change"));
  } catch (error) {
    setOptions(document.querySelector("#transactionTemplate"), activeTemplates(), "None", preferredTemplateId);
  }
}

let bulkEntryErrorId = 0;

function addBulkEntryRow(hanging = true) {
  const row = document.querySelector("#bulkEntryRows").insertRow();
  if (hanging) row.classList.add("bulkHangingRow");
  const dateInput = document.createElement("input"); dateInput.type = "date"; dateInput.value = localCalendarDate();
  const accountSelect = document.createElement("select"); setAccountOptions(accountSelect, activeAccountsWith(), "Select account");
  const descriptionInput = document.createElement("input"); descriptionInput.setAttribute("aria-label", "Description");
  const categorySelect = document.createElement("select"); setMixedCategoryOptions(categorySelect, selectableCategoriesWith(), "Select category");
  const amountInput = document.createElement("input"); amountInput.inputMode = "decimal"; amountInput.placeholder = "0.00";
  for (const control of [dateInput, accountSelect, descriptionInput, categorySelect, amountInput]) row.insertCell().append(control);
  attachDescriptionTypeAhead(descriptionInput);
  const actionCell = row.insertCell();
  const status = document.createElement("p");
  status.dataset.bulkError = "";
  status.id = `bulk-row-error-${++bulkEntryErrorId}`;
  status.className = "fieldError";
  status.setAttribute("role", "alert");
  status.hidden = true;
  actionCell.append(status);
  const fields = ["date", "accountId", "description", "categoryId", "amount"];
  [dateInput, accountSelect, descriptionInput, categorySelect, amountInput].forEach((control, index) => {
    control.dataset.errorField = fields[index];
  });
  const finishRow = () => {
    if (!row.classList.contains("bulkHangingRow")) return;
    const complete = dateInput.value && accountSelect.value && descriptionInput.value.trim()
      && categorySelect.value && amountInput.value.trim();
    if (!complete) return;
    row.classList.remove("bulkHangingRow");
    actionCell.append(actionButton("Remove", () => row.remove()));
    addBulkEntryRow(true);
  };
  row.addEventListener("input", finishRow); row.addEventListener("change", finishRow);
}

function newBulkEntry() {
  const form = document.querySelector("#bulkEntryForm"); form.reset();
  document.querySelector("#bulkEntryRows").replaceChildren();
  addBulkEntryRow(true);
  openDialog(document.querySelector("#bulkEntryDialog"), form);
}

async function saveBulkEntry(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (form.writeBusy) return;
  const entryRows = [...document.querySelectorAll("#bulkEntryRows tr")];
  const rows = entryRows.map((row) => Object.fromEntries(
    [...row.querySelectorAll("[data-error-field]")].map((control) => [control.dataset.errorField, control.value])
  ));
  showFormError(form, {message: ""});
  for (const row of entryRows) {
    row.querySelector("[data-bulk-error]").hidden = true;
    for (const control of row.querySelectorAll("[data-server-invalid]")) clearInvalidField(control);
  }
  form.writeBusy = true;
  try { await api("/api/transactions/bulk", {method: "POST", body: JSON.stringify({rows})}); }
  catch (error) {
    if (!error.rows?.length) { showFormError(form, error); return; }
    showFormError(form, {message: "Fix the marked rows. Nothing saved."});
    let first;
    for (const failure of error.rows) {
      const row = entryRows[failure.row - 1];
      if (!row) continue;
      const status = row.querySelector("[data-bulk-error]");
      status.textContent = failure.error;
      status.hidden = false;
      const control = row.querySelector(`[data-error-field="${failure.field}"]`);
      markInvalidField(control, status);
      first ||= control || row.querySelector("[data-error-field]");
    }
    first?.focus();
    return;
  } finally { form.writeBusy = false; }
  document.querySelector("#bulkEntryDialog").close();
  await refreshAfterSave(refreshDailyPage);
}

function editOrdinaryTransaction(transaction) {
  const form = document.querySelector("#transactionForm");
  form.reset();
  document.querySelector("#transactionId").value = transaction.id;
  configurePendingEntry("Transaction", true, transaction.categoryId ? `/api/transactions/${transaction.id}` : null);
  document.querySelector("#transactionSetupHelp").hidden = true;
  form.dataset.previousAccountId = transaction.accountId;
  form.dataset.originalValues = JSON.stringify({date:transaction.date,accountId:String(transaction.accountId),description:transaction.description,categoryId:String(transaction.categoryId||""),amount:(transaction.enteredAmountCents/100).toFixed(2),pinned:Boolean(transaction.pinned),alsoLogReimbursement:false});
  document.querySelector("#deleteTransactionButton").hidden = false;
  document.querySelector("#transactionDate").value = transaction.date;
  document.querySelector("#transactionDescription").value = transaction.description;
  document.querySelector("#transactionAmount").value = (transaction.enteredAmountCents / 100).toFixed(2);
  document.querySelector("#transactionPinned").checked = Boolean(transaction.pinned);
  document.querySelector("#transactionDialogTitle").textContent = "Edit Transaction";
  setAccountOptions(document.querySelector("#transactionAccount"), activeAccountsWith(transaction.accountId), "Select account", transaction.accountId);
  const category = document.querySelector("#transactionCategory");
  category.required = Boolean(transaction.categoryId);
  setMixedCategoryOptions(category, selectableCategoriesWith(transaction.categoryId), transaction.categoryId ? "Select category" : "Uncategorized", transaction.categoryId);
  showTransactionCategoryError();
  setOptions(document.querySelector("#transactionTemplate"), activeTemplates(), "None");
  document.querySelector("#showAllTemplatesLabel").hidden = true;
  updateReimbursementAvailability();
  document.querySelector("#transactionAmountHint").textContent = transaction.categoryId ? "Enter regular expenses and income as positive amounts. Use a negative amount for a refund or an income reversal." : "Uncategorized history uses the actual signed ledger amount.";
  openDialog(document.querySelector("#transactionDialog"), form);
}

function entryReimbursementPayload() {
  return {
    accountId: document.querySelector("#reimbursementAccount").value,
    description: document.querySelector("#reimbursementDescription").value,
    amount: document.querySelector("#reimbursementAmount").value,
    date: document.querySelector("#reimbursementDate").value,
  };
}

function entryFields(kind) {
  const value = (id) => document.querySelector("#" + id).value;
  if (kind === "Transfer") {
    return {
      date: value("transferDate"), fromAccountId: value("transferFromAccount"), toAccountId: value("transferToAccount"),
      amount: value("transferAmount"), description: value("transferDescription"),
    };
  }
  return {
    date: value("transactionDate"), accountId: value("transactionAccount"), description: value("transactionDescription"),
    categoryId: value("transactionCategory"), amount: value("transactionAmount"), pinned: document.querySelector("#transactionPinned").checked,
  };
}

function canSaveEntry(form) {
  if (form.pendingBusy || form.postingGoalsLoading) return false;
  if (!form.pendingSubmissionBody) return true;
  showFormError(form, {message: "Check Pending before saving to the ledger."});
  return false;
}

async function saveTransaction(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (!canSaveEntry(form)) return;
  const transactionId = document.querySelector("#transactionId").value;
  form.pendingBusy = true;
  if (!transactionId) await updateEntryGoalDirection(form);
  const alsoLogReimbursement = !transactionId && document.querySelector("#alsoLogReimbursement").checked;
  const payload = {...entryFields("Transaction"), alsoLogReimbursement};
  if (alsoLogReimbursement) payload.reimbursement = entryReimbursementPayload();
  if (!transactionId) {
    payload.goalChoice = entryGoalChoice("transactionGoal", form);
    if (alsoLogReimbursement) payload.reimbursement.goalChoice = entryGoalChoice("reimbursementGoal", form);
  }
  const body = JSON.stringify(payload);
  showFormError(form, {message: ""});
  try {
    const simulatorRecordPath = simulatorRecordingRowId && !transactionId ? `/api/simulator/plans/${simulator.plan.id}/rows/${simulatorRecordingRowId}/transaction` : null;
    await api(transactionId ? `/api/transactions/${transactionId}` : simulatorRecordPath || "/api/transactions", {method: transactionId ? "PATCH" : "POST", body});
  } catch (error) { showFormError(form, error); return; }
  finally { form.pendingBusy = false; }
  simulatorRecordingRowId = null;
  document.querySelector("#transactionDialog").close();
  const unchanged = transactionId && form.dataset.originalValues === JSON.stringify({...payload,accountId:String(payload.accountId),categoryId:String(payload.categoryId||""),amount:submittedMoneyValue(payload.amount)});
  if (!unchanged) {
    const affectedAccountIds = [payload.accountId];
    if (transactionId && form.dataset.previousAccountId && form.dataset.previousAccountId !== String(payload.accountId)) affectedAccountIds.push(form.dataset.previousAccountId);
    await ledgerNotification(transactionId ? "Saved - Transaction updated" : "Saved - Transaction added", affectedAccountIds);
  }
  await refreshAfterSave(refreshDailyPage);
}

async function removeEditedTransaction() {
  const form = document.querySelector("#transactionForm"),
    transactionId = document.querySelector("#transactionId").value;
  if (!transactionId) return;
  const linked = form.dataset.simulatorLinked === "true";
  if (!confirm(`Delete this transaction?${linked?" The linked Simulator row will return to Planned.":""}`)) return;
  const accountId = document.querySelector("#transactionAccount").value;
  return deleteLedgerEntry(form, `/api/transactions/${transactionId}`, "Deleted - Transaction deleted", [accountId]);
}

async function deleteLedgerEntry(form, url, message, accountIds) {
  try {
    await api(url, {method: "DELETE"});
    form.closest("dialog").close();
    await ledgerNotification(message, accountIds);
    await refreshAfterSave(refreshDailyPage, "Deleted. Page couldn’t refresh.");
  } catch (error) {
    showFormError(form, error);
  }
}

function newTransfer() {
  const form = document.querySelector("#transferForm");
  form.reset();
  document.querySelector("#transferId").value = "";
  configurePendingEntry("Transfer", false);
  form.dataset.simulatorLinked = "false";
  document.querySelector("#deleteTransferButton").hidden = true;
  document.querySelector("#transferDate").value = localCalendarDate();
  document.querySelector("#transferDescription").value = "Transfer";
  document.querySelector("#transferDialogTitle").textContent = "New Transfer";
  setAccountOptions(document.querySelector("#transferFromAccount"), transferAccountsWith(), "Select account");
  setAccountOptions(document.querySelector("#transferToAccount"), transferAccountsWith(), "Select account");
  updateTransferPresentation(false);
  openDialog(document.querySelector("#transferDialog"), form);
  loadEntryGoals(form);
}

function updateTransferPresentation(updateDescription = true) {
  const destinationSelect = document.querySelector("#transferToAccount");
  const destination = accounts.find((account) => String(account.id) === String(destinationSelect.value));
  const isPayment = destinationSelect.selectedOptions[0]?.dataset.accountClass === "credit";
  const paymentHint = document.querySelector("#transferPaymentHint");
  for(const [selectId,lineId] of [["#transferFromAccount","#transferFromBalance"],["#transferToAccount","#transferToBalance"]]){const selected=accounts.find((account)=>String(account.id) === String(document.querySelector(selectId).value));const line=document.querySelector(lineId);line.hidden=!selected||selected.accountClass==="system";if(selected&&selected.accountClass!=="system"){line.textContent=`Current Balance: ${friendlyAccountBalance(selected)}`;}}
  document.querySelector("#transferSubmitButton").textContent = isPayment ? "Make Payment" : "Save";
  paymentHint.hidden = !isPayment;
  paymentHint.replaceChildren();
  if (isPayment) {
    paymentHint.append(`This will be recorded as a payment to ${destination.name}. `);
  }
  if (updateDescription) {
    document.querySelector("#transferDescription").value = destination?.defaultTransferDescription ?? "Transfer";
  }
  refreshTransferAmountHelper();
}

async function refreshTransferAmountHelper() {
  // A later account selection or dialog reset invalidates earlier helper responses.
  const requestId = ++transferHelperRequest;
  const fromAccountId = document.querySelector("#transferFromAccount").value;
  const toAccountId = document.querySelector("#transferToAccount").value;
  const transferId = document.querySelector("#transferId").value;
  if (!fromAccountId || !toAccountId) return;
  const isCurrentRequest = () => requestId === transferHelperRequest && document.querySelector("#transferDialog").open
    && document.querySelector("#transferFromAccount").value === fromAccountId
    && document.querySelector("#transferToAccount").value === toAccountId
    && document.querySelector("#transferId").value === transferId;
  try {
    const result = await api(`/api/transfer-amount-helper?fromAccountId=${encodeURIComponent(fromAccountId)}&toAccountId=${encodeURIComponent(toAccountId)}&editing=${Boolean(transferId)}`);
    if (!isCurrentRequest() || !result.eligible) return;
    const hint = document.querySelector("#transferPaymentHint");
    hint.hidden = false;
    const helper = actionButton(result.label, () => {
      document.querySelector("#transferAmount").value = (result.amountCents / 100).toFixed(2);
    }, "transferAmountHelper");
    helper.setAttribute("aria-label", result.label);
    hint.append(helper);
  } catch (error) {
    if (isCurrentRequest()) showFormError(document.querySelector("#transferForm"), error);
  }
}

async function editTransfer(transferId) {
  try {
    const transfer = await api(`/api/transfers/${transferId}`);
    const form = document.querySelector("#transferForm");
    form.reset();
    document.querySelector("#transferId").value = transferId;
    configurePendingEntry("Transfer", true, `/api/transfers/${transferId}`);
    form.dataset.originalValues=JSON.stringify({date:transfer.date,fromAccountId:String(transfer.fromAccountId),toAccountId:String(transfer.toAccountId),amount:(transfer.amountCents/100).toFixed(2),description:transfer.description});
    document.querySelector("#deleteTransferButton").hidden = false;
    document.querySelector("#transferDate").value = transfer.date;
    document.querySelector("#transferAmount").value = (transfer.amountCents / 100).toFixed(2);
    document.querySelector("#transferDescription").value = transfer.description;
    document.querySelector("#transferDialogTitle").textContent = "Edit Transfer";
    setAccountOptions(document.querySelector("#transferFromAccount"), transferAccountsWith(transfer.fromAccountId), "Select account", transfer.fromAccountId);
    setAccountOptions(document.querySelector("#transferToAccount"), transferAccountsWith(transfer.toAccountId), "Select account", transfer.toAccountId);
    updateTransferPresentation(false);
    openDialog(document.querySelector("#transferDialog"), form);
  } catch (error) { document.querySelector("#transactionStatus").textContent = error.message; }
}

async function saveTransfer(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (!canSaveEntry(form)) return;
  const transferId = document.querySelector("#transferId").value;
  const payload = entryFields("Transfer");
  if (!transferId) {
    payload.fromGoalChoice = entryGoalChoice("transferFromGoal", form);
    payload.toGoalChoice = entryGoalChoice("transferToGoal", form);
  }
  const comparisonBody = JSON.stringify({...payload, amount: submittedMoneyValue(payload.amount)});
  showFormError(form, {message: ""});
  form.pendingBusy = true;
  try {
    const simulatorRecordPath = simulatorRecordingRowId && !transferId ? `/api/simulator/plans/${simulator.plan.id}/rows/${simulatorRecordingRowId}/transfer` : null;
    await api(transferId ? `/api/transfers/${transferId}` : simulatorRecordPath || "/api/transfers", {method: transferId ? "PATCH" : "POST", body: JSON.stringify(payload)});
  } catch (error) { showFormError(form, error); return; }
  finally { form.pendingBusy = false; }
  simulatorRecordingRowId = null;
  document.querySelector("#transferDialog").close();
  if (!transferId || form.dataset.originalValues !== comparisonBody) {
    await ledgerNotification(transferId ? "Saved - Transfer updated" : "Saved - Transfer added", [payload.fromAccountId, payload.toAccountId]);
  }
  await refreshAfterSave(refreshDailyPage);
}

async function removeEditedTransfer() {
  const form = document.querySelector("#transferForm"),
    transferId = document.querySelector("#transferId").value;
  if (!transferId) return;
  const linked = form.dataset.simulatorLinked === "true";
  if (!confirm(`Delete this transfer? Both ledger rows will be deleted.${linked?" The linked Simulator row will return to Planned.":""}`)) return;
  const accountIds = [document.querySelector("#transferFromAccount").value, document.querySelector("#transferToAccount").value];
  return deleteLedgerEntry(form, `/api/transfers/${transferId}`, "Deleted - Transfer deleted", accountIds);
}

function applyTransactionTemplate(event) {
  showTransactionCategoryError();
  const template = templates.find((item) => String(item.id) === String(event.target.value));
  if (!template) {
    document.querySelector("#transactionAccount").value = "";
    document.querySelector("#transactionDescription").value = "";
    document.querySelector("#transactionCategory").value = "";
    document.querySelector("#transactionAmount").value = "";
    updateReimbursementAvailability();
    return;
  }
  document.querySelector("#transactionAccount").value = template.accountId || "";
  document.querySelector("#transactionDescription").value = template.description || "";
  document.querySelector("#transactionCategory").value = template.categoryId || "";
  document.querySelector("#transactionAmount").value = template.prefillAmount && template.enteredAmountCents !== null ? (template.enteredAmountCents / 100).toFixed(2) : "";
  updateReimbursementAvailability();
}

function updateReimbursementAvailability() {
  const category = categories.find((item) => String(item.id) === String(document.querySelector("#transactionCategory").value));
  const available = !document.querySelector("#transactionId").value && category?.offerReimbursement && !category.hasChildren;
  document.querySelector("#alsoLogReimbursementLabel").hidden = !available;
  if (!available) document.querySelector("#alsoLogReimbursement").checked = false;
  updateReimbursementFields();
}

function updateReimbursementFields() {
  updatePendingEntryAvailability();
  const enabled = !document.querySelector("#alsoLogReimbursementLabel").hidden && document.querySelector("#alsoLogReimbursement").checked;
  const fields = document.querySelector("#reimbursementFields");
  fields.hidden = !enabled;
  for (const control of fields.querySelectorAll("input, select")) control.required = enabled;
  if (enabled) {
    if (!document.querySelector("#reimbursementAmount").value) document.querySelector("#reimbursementAmount").value = document.querySelector("#transactionAmount").value;
    if (!document.querySelector("#reimbursementDate").value) document.querySelector("#reimbursementDate").value = document.querySelector("#transactionDate").value;
  }
}

function percentage(value, {useGrouping = false, minimumFractionDigits = 2} = {}) {
  if (value === null) return "Unavailable";
  return `${(value / 100).toLocaleString(browserSession?.ledgerPreferences?.locale || "en-US", {useGrouping, minimumFractionDigits, maximumFractionDigits: 2})}%`;
}

function showDashboardSpendingValue(toggle, showExact) {
  toggle.dataset.showExact = String(showExact);
  const label = showExact ? toggle.dataset.exactLabel : toggle.dataset.thresholdLabel;
  const action = showExact ? "Show threshold" : "Show exact spending percentage";
  toggle.textContent = label;
  toggle.setAttribute("aria-label", `${label}. ${action}`);
}

function renderDashboardSpendingPercentage(dashboard) {
  const threshold = 400;
  const value = dashboard.spendingPercentageHundredths;
  const toggle = document.getElementById("dashboardSpendingToggle");
  const percentageLabel = document.getElementById("dashboardSpendingPercentage");
  const overThreshold = value !== null && value > threshold * 100;
  const period = [dashboardQuery(), dashboard.periodStart, dashboard.periodEnd].join("|");
  const keepExact = toggle.dataset.period === period && toggle.dataset.showExact === "true";
  toggle.dataset.period = period;
  toggle.hidden = !overThreshold;
  percentageLabel.hidden = overThreshold;
  if (overThreshold) {
    toggle.dataset.thresholdLabel = `Over ${threshold}%`;
    toggle.dataset.exactLabel = percentage(value, {useGrouping: true, minimumFractionDigits: 0});
    showDashboardSpendingValue(toggle, keepExact);
  } else {
    toggle.dataset.showExact = "false";
    percentageLabel.textContent = percentage(value, {useGrouping: true});
  }
}

function addDashboardAmountRow(body, name, amountCents, percentageHundredths, perDayCents, className = "") {
  const row = body.insertRow();
  row.className = className;
  row.insertCell().textContent = name;
  for (const value of [dollars(amountCents), percentage(percentageHundredths), dollars(perDayCents)]) {
    const cell = row.insertCell(); cell.className = "amount"; cell.textContent = value;
  }
}

function renderDashboardAccounts(dashboard) {
  const savingsAccounts = new Map((dashboard.savingsGoals?.accounts ?? []).map((account) => [account.accountId, account]));
  const hideZero = document.querySelector("#hideZeroBalances").checked;
  const cashRows = document.querySelector("#cashAccountRows");
  const creditRows = document.querySelector("#creditAccountRows");
  cashRows.replaceChildren(); creditRows.replaceChildren();
  let cashTotal = 0;
  const orderedAccounts = [...dashboard.accounts].sort((left, right) => Number(left.balanceCents === 0) - Number(right.balanceCents === 0));
  for (const account of orderedAccounts) {
    if (account.accountClass === "cash") {
      cashTotal += account.balanceCents;
      const goalAccount = savingsAccounts.get(account.id);
      if (hideZero && account.balanceCents === 0 && account.minimumStatus?.state !== "red" && !goalAccount?.savedCents) continue;
      const row = cashRows.insertRow();
      const accountCell = row.insertCell();
      const balance = row.insertCell(); balance.className = "amount"; balance.textContent = friendlyAccountBalance(account);
      if (goalAccount) {
        if (goalAccount.overAllocated) row.classList.add("savingsGoalShortfall");
        renderSavingsAccountDetails(row, goalAccount, dashboard.savingsGoals.goals.filter((goal) => goal.accountId === account.id));
      } else {
        accountCell.textContent = account.name;
      }
      if (account.minimumStatus) accountCell.append(" ", statusBadge(account.minimumStatus));
    } else {
      if (hideZero && account.balanceCents === 0) continue;
      const row = creditRows.insertRow(); const accountCell = row.insertCell(); accountCell.textContent = account.name;
      const balance = row.insertCell(); balance.className = "amount";
      balance.textContent = friendlyAccountBalance(account);
      if (account.utilization) accountCell.append(" ", statusBadge(account.utilization));
    }
  }
  const banner=document.querySelector("#minimumBalanceBanner"),lines=document.querySelector("#minimumBalanceAlertLines");lines.replaceChildren();for(const alert of dashboard.minimumBalanceAlerts){const line=document.createElement("div");line.textContent=`${alert.accountName}: ${alert.label}`;lines.append(line);}banner.hidden=dashboard.minimumBalanceAlerts.length===0;
  const utilizationBanner=document.querySelector("#creditUtilizationBanner"),utilizationLines=document.querySelector("#creditUtilizationAlertLines");utilizationLines.replaceChildren();for(const alert of dashboard.creditUtilizationAlerts){const line=document.createElement("div");line.textContent=`${alert.accountName}: ${dollars(alert.balanceCents)} (${alert.utilizationLabel}) — ${alert.warningLabel} warning reached`;utilizationLines.append(line);}utilizationBanner.hidden=dashboard.creditUtilizationAlerts.length===0;
  document.querySelector("#cashTotal").textContent = dollars(cashTotal);
  document.querySelector("#totalCreditBalance").textContent = dashboard.totalCreditBalanceCents >= 0
    ? dollars(dashboard.totalCreditBalanceCents)
    : `${dollars(-dashboard.totalCreditBalanceCents)} credit`;
  const totalBadge = document.querySelector("#totalCreditUtilization");
  document.querySelector("#totalCreditUtilizationRow").hidden = !dashboard.totalUtilization;
  if (dashboard.totalUtilization) {
    const badge = statusBadge(dashboard.totalUtilization);
    totalBadge.textContent = badge.textContent;
    totalBadge.className = badge.className;
    totalBadge.setAttribute("aria-label", badge.getAttribute("aria-label"));
  }
}

function renderDashboardCategories(dashboard) {
  const body = document.querySelector("#expenseCategoryRows"); body.replaceChildren();
  const categoryError = document.querySelector("#categoryReportingError");
  categoryError.textContent = dashboard.categoryReportingError || "";
  categoryError.hidden = !dashboard.categoryReportingError;
  document.querySelector("#expenseCategoryTable").hidden = Boolean(dashboard.categoryReportingError);
  if (dashboard.categoryReportingError) return;
  const hideZero = document.querySelector("#hideZeroBalances").checked;
  for (const category of dashboard.categories.filter((item) => item.parentCategoryId === null)) {
    const children = dashboard.categories.filter((item) => item.parentCategoryId === category.id);
    if (children.length) {
      if (!hideZero || children.some((item) => item.amountCents !== 0)) addDashboardAmountRow(body, category.name, category.amountCents, category.percentageHundredths, category.perDayCents, "needsRollup");
      for (const child of children) if (!hideZero || child.amountCents !== 0) addDashboardAmountRow(body, child.name, child.amountCents, child.percentageHundredths, child.perDayCents, "needsChild");
    } else if (!hideZero || category.amountCents !== 0) addDashboardAmountRow(body, category.name, category.amountCents, category.percentageHundredths, category.perDayCents);
  }
}

function renderDashboardAccountTotals(selector, accounts, hideZero) {
  const body = document.querySelector(selector);
  body.replaceChildren();
  for (const account of accounts) {
    if (hideZero && account.amountCents === 0) continue;
    const row = body.insertRow();
    row.insertCell().textContent = account.name;
    for (const value of [dollars(account.amountCents), percentage(account.percentageHundredths)]) {
      const cell = row.insertCell();
      cell.className = "amount";
      cell.textContent = value;
    }
  }
}

function renderDashboardAmountGroups(selector, groups, hideZero, {members = "accounts", groupLabel = "label", memberLabel = "name", signed = false} = {}) {
  const body = document.querySelector(selector);
  body.replaceChildren();
  for (const group of groups) {
    const visibleItems = group[members].filter((item) => !hideZero || !item.isZero);
    if (!visibleItems.length) continue;
    const groupRow = body.insertRow();
    groupRow.className = "expenseDetailGroup";
    const heading = document.createElement("th");
    heading.scope = "row";
    heading.textContent = group[groupLabel];
    groupRow.append(heading);
    const subtotal = groupRow.insertCell();
    subtotal.className = "amount";
    subtotal.textContent = dollars(group.amountCents, signed);
    for (const item of visibleItems) {
      const row = body.insertRow();
      row.className = "expenseDetailChild";
      row.insertCell().textContent = item[memberLabel];
      const amount = row.insertCell();
      amount.className = "amount";
      amount.textContent = dollars(item.amountCents, signed);
    }
  }
}

function showDashboardBreakdown(view) {
  for (const panel of document.querySelectorAll("[data-breakdown-panel]")) {
    panel.hidden = panel.dataset.breakdownPanel !== view;
  }
}

function prepareReportPrint() {
  const page = document.querySelector("main > .printPage:not([hidden])");
  if (!page) return;
  for (const button of page.querySelectorAll(".sortButton, #dashboardSpendingToggle:not([hidden]), #simulatorResultRows .savingsGoalDisclosure")) {
    appendPrintValue(button, button.textContent);
  }
  if (page.id !== "dashboardPage") return;

  const breakdown = document.getElementById("dashboardBreakdown").selectedOptions[0]?.textContent;
  const dates = lastDashboard?.periodStart && lastDashboard?.periodEnd
    ? `${lastDashboard.periodStart} to ${lastDashboard.periodEnd}`
    : "";
  document.getElementById("dashboardPrintBreakdown").textContent = [breakdown, dates].filter(Boolean).join(" · ");

  const offlineNavigation = document.getElementById("offlineNavigation");
  const status = document.getElementById("dashboardPrintStatus");
  status.textContent = offlineNavigation.hidden
    ? cachedBalanceSnapshot ? document.getElementById("dashboardRefreshMessage").textContent : ""
    : offlineNavigation.textContent;
  status.hidden = !status.textContent;
}

let openTransactionActions = null;

function closeTransactionActions(restoreFocus = false) {
  if (!openTransactionActions) return;
  const {button, panel} = openTransactionActions;
  openTransactionActions = null;
  button.setAttribute("aria-expanded", "false");
  button.removeAttribute("aria-controls");
  panel.remove();
  if (restoreFocus && button.isConnected) button.focus({preventScroll: true});
}

function closeTransactionActionsIn(tableBody) {
  if (openTransactionActions && tableBody.contains(openTransactionActions.button)) closeTransactionActions();
}

function repositionTransactionActions(event) {
  if (!openTransactionActions) return;
  const {button, panel} = openTransactionActions;
  if (event.target instanceof Node && panel.contains(event.target)) return;
  if (!button.isConnected || !positionFloatingPanel(panel, button, {alignEnd: true})) {
    closeTransactionActions();
  }
}

function transactionRowActions(transaction) {
  const actions = [];
  const isTransfer = Boolean(transaction.transferId || transaction.combinedTransfer);
  if (transaction.simulatorEligible) actions.push(["Send to Simulator", () => openSendToSimulator(transaction)]);
  if (!isTransfer) actions.push(["Save as Template", () => openTemplateFromTransaction(transaction)]);
  const canDuplicate = isTransfer
    ? transaction.combinedTransfer && [transaction.fromAccountId, transaction.toAccountId].every((id) => accounts.some((account) => account.id === id && account.active))
    : activeAccountsWith().some((account) => account.id === transaction.accountId)
      && selectableCategoriesWith().some((category) => category.id === transaction.categoryId);
  if (canDuplicate) actions.push(["Duplicate", () => duplicateTransaction(transaction)]);
  actions.push(["Edit", () => transaction.transferId ? editTransfer(transaction.transferId) : editOrdinaryTransaction(transaction),
    {separatorBefore: true}]);
  return actions;
}

function appendTransactionActions(cell, transaction) {
  appendRowActions(cell, transaction.description, () => transactionRowActions(transaction));
}

function appendRowActions(cell, name, getActions) {
  if (offlineMode || browserSession?.role === "auditor") return;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "transactionActionToggle";
  button.textContent = "☰";
  button.setAttribute("aria-label", `Actions for ${name}`);
  button.setAttribute("aria-expanded", "false");
  button.addEventListener("click", () => {
    if (offlineMode) return;
    const alreadyOpen = openTransactionActions?.button === button;
    closeTransactionActions(alreadyOpen);
    if (alreadyOpen) return;

    const panel = document.createElement("div");
    panel.id = "transactionActionsPanel";
    panel.className = "transactionActionsPanel";
    panel.setAttribute("role", "group");
    panel.setAttribute("aria-label", button.getAttribute("aria-label"));
    for (const [index, [label, action, options = {}]] of getActions().entries()) {
      if (index > 0 && options.separatorBefore) panel.append(document.createElement("hr"));
      const item = document.createElement("button");
      item.type = "button";
      item.textContent = label;
      if (options.className) item.className = options.className;
      item.addEventListener("click", () => {
        closeTransactionActions(true);
        action();
      });
      panel.append(item);
    }
    document.body.append(panel);
    openTransactionActions = {button, panel};
    button.setAttribute("aria-controls", panel.id);
    button.setAttribute("aria-expanded", "true");
    if (positionFloatingPanel(panel, button, {alignEnd: true})) panel.firstElementChild.focus({preventScroll: true});
    else closeTransactionActions();
  });
  cell.append(button);
}

function renderRecentTransactions(rows) {
  document.querySelector("#recentEmptyState").hidden = rows.length > 0;
  document.querySelector("#recentEntryGuidance").hidden = rows.length > 0 || activeAccountsWith().length === 0 || selectableCategoriesWith().length === 0 || browserSession?.role === "auditor";
  renderDashboardTransactions(document.querySelector("#recentTransactionRows"), rows);
}

function renderQuickUpdates(rows) {
  document.querySelector("#quickUpdatesSection").hidden = rows.length === 0;
  renderDashboardTransactions(document.querySelector("#quickUpdateRows"), rows, true);
}

function renderDashboardTransactions(body, rows, pinned = false) {
  closeTransactionActionsIn(body);
  body.replaceChildren();
  for (const transaction of rows) {
    const row = body.insertRow();
    for (const value of [friendlyCalendarDate(transaction.date), transaction.accountName, transaction.description, transaction.categoryName || "—"]) row.insertCell().textContent = value;
    const signed = !transaction.categoryId && (pinned || !transaction.combinedTransfer);
    const amount = row.insertCell();
    amount.className = "amount";
    amount.textContent = dollars(transaction.displayAmountCents ?? transaction.amountCents, signed);
    appendTransactionActions(row.insertCell(), transaction);
  }
}

function dashboardQuery() {
  const query = new URLSearchParams({period: document.querySelector("#dashboardPeriod").value});
  if (query.get("period") === "custom") {
    query.set("startDate", document.querySelector("#dashboardStartDate").value);
    query.set("endDate", document.querySelector("#dashboardEndDate").value);
  }
  return query.toString();
}

function dashboardRefreshLabel(message, {updating = false} = {}) {
  const status = document.querySelector("#dashboardRefreshMessage");
  status.classList.toggle("dashboardRefreshing", updating);
  status.textContent = message;
  if (cachedBalanceSnapshot) {
    const timestamp = document.createElement("span");
    timestamp.className = "dashboardRefreshTimestamp";
    const saved = offlineUpdatedLabel(cachedBalanceSnapshot.savedAt, new Date(), browserSession?.ledgerPreferences?.locale).replace(/^Updated/, "Last updated");
    timestamp.textContent = `${message ? " · " : ""}${saved}`;
    status.append(timestamp);
  }
}

function clearCachedDashboardBalances() {
  if (!cachedBalanceSnapshot) return;
  cachedBalanceSnapshot = null;
  document.body.dataset.cachedBalances = "false";
  dashboardRefreshLabel("");
  for (const id of ["cashAccountRows", "creditAccountRows", "cashTotal", "totalCreditBalance", "minimumBalanceAlertLines", "creditUtilizationAlertLines", "totalCreditUtilization"]) document.getElementById(id).replaceChildren();
  for (const id of ["minimumBalanceBanner", "creditUtilizationBanner", "savingsGoalsBanner", "totalCreditUtilizationRow"]) document.getElementById(id).hidden = true;
}

async function showCachedDashboardBalances() {
  if (!browserSession?.userId || !browserSession.ledgerId || currentPath !== "/") return;
  const {userId, ledgerId} = browserSession;
  try {
    const {snapshots} = await OfflineFinance.available(userId);
    if (offlineMode || lastDashboard || browserSession?.userId !== userId || browserSession?.ledgerId !== ledgerId) return;
    const snapshot = snapshots.find((item) => item.userId === userId && item.ledgerId === ledgerId);
    if (!snapshot) return;
    renderDashboardAccounts(snapshot.dashboard);
    cachedBalanceSnapshot = snapshot;
    document.body.dataset.cachedBalances = "true";
    dashboardRefreshLabel("Updating…", {updating: true});
  } catch { /* An unavailable cache never prevents the normal online load. */ }
}

async function loadDashboard(background = false) {
  const requestId = ++dashboardRequestId;
  const selectedQuery = dashboardQuery(), ledgerId = browserSession?.ledgerId;
  dashboardRefreshLabel("Updating…", {updating: true});
  document.querySelector("#dashboardRefreshRetry").hidden = true;
  const dateError = document.querySelector("#dashboardDateError");
  if (dateError) {
    dateError.textContent = "";
    for (const id of ["dashboardStartDate", "dashboardEndDate"]) {
      const input = document.querySelector(`#${id}`);
      if (input.hasAttribute("data-server-invalid")) clearInvalidField(input);
    }
  }
  try {
    const dashboard = await api(`/api/dashboard?${selectedQuery}&includeSavingsGoals=true`, {background: background === true});
    if (requestId !== dashboardRequestId || selectedQuery !== dashboardQuery() || ledgerId !== browserSession?.ledgerId) return;
    renderDashboard(dashboard);
    cachedBalanceSnapshot = null;
    document.body.dataset.cachedBalances = "false";
    dashboardCurrentDate = dashboard.currentDate;
    lastDashboard = dashboard;
    lastDashboardQuery = dashboardQuery();
    await cacheDashboard();
    dashboardRefreshLabel("");
  } catch (error) {
    if (requestId !== dashboardRequestId || selectedQuery !== dashboardQuery() || offlineMode) return;
    if (dateError && ["startDate", "endDate"].includes(error.field)) {
      dateError.textContent = error.message;
      const input = document.querySelector(error.field === "startDate" ? "#dashboardStartDate" : "#dashboardEndDate");
      markInvalidField(input, dateError);
      dashboardRefreshLabel("");
      return;
    }
    dashboardRefreshLabel(error.status === 401 || error.status === 403 ? error.message : "Couldn't refresh");
    document.querySelector("#dashboardRefreshRetry").hidden = false;
  }
}

function setLastYearOption(period, available) {
  const lastYear = period.querySelector('option[value="lastYear"]');
  if (available && !lastYear) {
    period.insertBefore(option(period, "lastYear", "Last Year"), period.querySelector('option[value="last30Days"]'));
  } else if (!available) {
    lastYear?.remove();
  }
}

const fiscalPeriodLabels = {fiscalYearToDate: "Fiscal Year to Date", lastFiscalYear: "Last Fiscal Year"};

function setFiscalPeriodOptions(period, linkedValue = period.value) {
  const showFiscal = (browserSession?.ledgerPreferences?.fiscalYearStartMonth || 1) !== 1;
  const before = period.querySelector('option[value="last30Days"]');
  for (const [value, label] of Object.entries(fiscalPeriodLabels)) {
    const existing = period.querySelector(`option[value="${value}"]`);
    if ((showFiscal || value === linkedValue) && !existing) period.insertBefore(option(period, value, label), before);
    if (!showFiscal && value !== linkedValue) existing?.remove();
  }
}

function labelCalendarMonthPresets(period, currentDate) {
  if (!currentDate) return;
  const reportingMonth = new Date(`${currentDate.slice(0, 7)}-01T00:00:00Z`);
  const monthFormat = {month: "long", timeZone: "UTC"};
  const locale = browserSession?.ledgerPreferences?.locale || "en-US";
  period.querySelector('option[value="thisMonth"]').textContent = `This Month (${reportingMonth.toLocaleDateString(locale, monthFormat)})`;
  reportingMonth.setUTCMonth(reportingMonth.getUTCMonth() - 1);
  period.querySelector('option[value="lastMonth"]').textContent = `Last Month (${reportingMonth.toLocaleDateString(locale, monthFormat)})`;
}

function renderDashboard(dashboard) {
  const period = document.querySelector("#dashboardPeriod");
  if (period.value === "lastYear" && !dashboard.lastYearAvailable) selectDashboardCustomRange(dashboard);
  setLastYearOption(period, dashboard.lastYearAvailable);
  labelCalendarMonthPresets(period, dashboard.currentDate);
  renderDashboardAccounts(dashboard);
  renderSavingsGoalAlerts(dashboard.savingsGoals?.accounts ?? []);
  renderDashboardCategories(dashboard);
  const hideZero = document.querySelector("#hideZeroBalances").checked;
  renderDashboardAccountTotals("#expenseAccountRows", dashboard.accountsByExpense, hideZero);
  renderDashboardAmountGroups("#expenseAccountCategoryRows", dashboard.expensesByAccountAndCategory, hideZero, {
    members: "categories", groupLabel: "name", memberLabel: "displayName"
  });
  renderDashboardAmountGroups("#expenseCategoryAccountRows", dashboard.expensesByCategoryAndAccount, hideZero, {groupLabel: "displayName"});
  renderDashboardAccountTotals("#incomeAccountRows", dashboard.accountsByIncome, hideZero);
  renderDashboardAmountGroups("#netChangeAccountRows", dashboard.netChangeGroups, hideZero);
  renderDashboardAmountGroups("#balanceChangeAccountRows", dashboard.balanceChangeGroups, hideZero, {signed: true});
  renderRecentTransactions(dashboard.recentTransactions);
  renderQuickUpdates(dashboard.quickUpdates);
  document.querySelector("#dashboardExpenses").textContent = dollars(dashboard.expensesCents);
  document.querySelector("#dashboardIncome").textContent = dollars(dashboard.incomeCents);
  document.querySelector("#dashboardNet").textContent = dollars(dashboard.netCents);
  renderDashboardSpendingPercentage(dashboard);
  document.querySelector("#dashboardPerDay").textContent = dollars(dashboard.perDayCents);
}

function updateDashboardCustomDates() {
  const custom = document.querySelector("#dashboardPeriod").value === "custom";
  document.querySelector("#dashboardCustomDates").hidden = !custom;
  document.querySelector("#dashboardStartDate").disabled = !custom;
  document.querySelector("#dashboardEndDate").disabled = !custom;
  if (!custom) {
    document.querySelector("#dashboardDateError").textContent = "";
    for (const id of ["dashboardStartDate", "dashboardEndDate"]) {
      const input = document.querySelector(`#${id}`);
      if (input.hasAttribute("data-server-invalid")) clearInvalidField(input);
    }
  }
  return custom;
}

function selectDashboardCustomRange({periodStart, periodEnd}) {
  document.querySelector("#dashboardStartDate").value = periodStart;
  document.querySelector("#dashboardEndDate").value = periodEnd;
  document.querySelector("#dashboardPeriod").value = "custom";
  updateDashboardCustomDates();
}

function replaceNamedMonthOptions(select, months) {
  for (const item of [...select.options]) if (item.value.startsWith("month:")) item.remove();
  const customOption = select.querySelector('option[value="custom"]');
  for (const month of months) select.insertBefore(option(select, month.value, month.label), customOption);
}

function namedMonthLabel(month) {
  const date = new Date(`${month}-01T00:00:00Z`);
  return Number.isNaN(date.getTime()) ? month : date.toLocaleDateString(browserSession?.ledgerPreferences?.locale || "en-US", {month: "long", year: "numeric", timeZone: "UTC"});
}

async function initializeDashboardPeriods(background = false, transactionHistory = false) {
  const path = transactionHistory ? "/api/report-periods?view=dashboard&includeMetadata=true" : "/api/report-periods?view=dashboard";
  const reportPeriods = await api(path, {background: background === true});
  const select = document.querySelector(transactionHistory ? "#periodFilter" : "#dashboardPeriod");
  const months = transactionHistory ? reportPeriods.months : reportPeriods;
  setFiscalPeriodOptions(select);
  if (transactionHistory) {
    select.querySelector("[data-linked-period]")?.remove();
    setLastYearOption(select, reportPeriods.lastYearAvailable);
    labelCalendarMonthPresets(select, reportPeriods.currentDate);
  } else if (select.value.startsWith("month:") && !months.includes(select.value.slice(6))) {
    const query = dashboardQuery();
    const range = lastDashboardQuery === query
      ? lastDashboard
      : await api(`/api/dashboard?${query}`, {background: background === true});
    if (dashboardQuery() === query) selectDashboardCustomRange(range);
  }
  const selectedValue = select.value;
  replaceNamedMonthOptions(select, months.map((month) => ({
    value: `month:${month}`,
    label: namedMonthLabel(month),
  })));
  select.value = selectedValue;
}

function renderAccounts() {
  const cashBody = document.querySelector("#settingsCashAccountRows");
  const creditBody = document.querySelector("#settingsCreditAccountRows");
  const systemBody = document.querySelector("#settingsSystemAccountRows");
  cashBody.replaceChildren(); creditBody.replaceChildren(); systemBody.replaceChildren();
  for (const account of accounts.filter((item) => item.accountClass === "cash")) {
    const row = cashBody.insertRow();
    row.insertCell().textContent = account.name + (account.active ? "" : " (archived)");
    row.insertCell().textContent = account.accountSubtype || "—";
    const minimum = row.insertCell(); minimum.className = "amount minimumColumn"; minimum.textContent = account.minimumBalanceCents !== null ? dollars(account.minimumBalanceCents) : "—";
    row.insertCell().textContent = account.pinnedForSelection ? "Yes" : "No";
    const actions = row.insertCell(); actions.className = "rowActions";
    actions.append(actionButton("Edit", () => editAccount(account)));
  }
  for (const account of accounts.filter((item) => item.accountClass === "credit")) {
    const row = creditBody.insertRow();
    row.insertCell().textContent = account.name + (account.active ? "" : " (archived)");
    row.insertCell().textContent = account.accountSubtype || "—";
    const creditLimit = row.insertCell(); creditLimit.className = "amount"; creditLimit.textContent = account.creditLimitCents === null ? "—" : dollars(account.creditLimitCents);
    const warning = row.insertCell(); warning.className = "amount"; warning.textContent = account.utilizationWarningBasisPoints === null ? "—" : `${Math.floor(account.utilizationWarningBasisPoints / 100)}.${String(account.utilizationWarningBasisPoints % 100).padStart(2, "0")}%`;
    row.insertCell().textContent = account.pinnedForSelection ? "Yes" : "No";
    const actions = row.insertCell(); actions.className = "rowActions";
    actions.append(actionButton("Edit", () => editAccount(account)));
  }
  for (const account of accounts.filter((item) => item.accountClass === "system")) {
    const row = systemBody.insertRow();
    row.insertCell().textContent = account.name;
    row.insertCell().textContent = "Transfer boundary for money outside NPF";
  }
}

function updateCreditLimitVisibility() {
  const visible = document.querySelector("#accountClass").value === "credit" && document.querySelector("#accountSubtype").value === "Credit Card";
  document.querySelector("#creditCardFields").hidden = !visible;
  if (!visible) {
    document.querySelector("#creditLimit").value = "";
    document.querySelector("#utilizationWarning").value = "";
  }
}
function updateAccountSubtypeOptions(currentValue = "") {
  const select = document.querySelector("#accountSubtype");
  select.replaceChildren();
  option(select, "", "None");
  const cash = document.querySelector("#accountClass").value === "cash";
  const values = !cash ? [
    ["Credit Card", "Credit Card"],
    ["Personal Loan", "Personal Loan"],
    ["Other", "Other"]
  ] : [
    ["checking", "Checking"],
    ["savings", "Savings"],
    ["other", "Other"]
  ];
  for (const [value, label] of values) option(select, value, label);
  select.value = currentValue;
  document.querySelector("#cashMinimumFields").hidden = !cash;
  updateCreditLimitVisibility();
}
function newAccount() {
  document.querySelector("#accountPinnedForSelection").disabled = false;
  const form = document.querySelector("#accountForm");
  form.reset();
  document.querySelector("#accountId").value = "";
  updateAccountSubtypeOptions();
  document.querySelector("#accountDialogTitle").textContent = "New Account";
  document.querySelector("#accountActiveLabel").hidden = true;
  document.querySelector("#openingBalanceFields").hidden = false;
  document.querySelector("#reconciliationFields").hidden = true;
  openDialog(document.querySelector("#accountDialog"), form);
}
function editAccount(account) {
  const form = document.querySelector("#accountForm");
  form.reset();
  document.querySelector("#accountId").value = account.id;
  document.querySelector("#accountName").value = account.name;
  document.querySelector("#accountClass").value = account.accountClass;
  updateAccountSubtypeOptions(account.accountSubtype || "");
  document.querySelector("#creditLimit").value = account.creditLimitCents ? (account.creditLimitCents / 100).toFixed(2) : "";
  document.querySelector("#utilizationWarning").value = account.utilizationWarningBasisPoints ? `${Math.floor(account.utilizationWarningBasisPoints/100)}.${String(account.utilizationWarningBasisPoints%100).padStart(2,"0")}` : "";
  document.querySelector("#minimumBalance").value = account.minimumBalanceCents ? (account.minimumBalanceCents / 100).toFixed(2) : "";
  document.querySelector("#minimumCautionPercent").value = account.minimumCautionPercent ?? 25;
  document.querySelector("#accountActive").checked = Boolean(account.active);
  document.querySelector("#accountPinnedForSelection").checked = Boolean(account.pinnedForSelection);
  document.querySelector("#accountPinnedForSelection").disabled = !account.active;
  document.querySelector("#accountDialogTitle").textContent = "Edit Account";
  document.querySelector("#accountActiveLabel").hidden = false;
  document.querySelector("#openingBalanceFields").hidden = true;
  document.querySelector("#reconciliationFields").hidden = false;
  document.querySelector("#actualBalance").value = "";
  document.querySelector("#reconciliationStatus").textContent = "";
  setReconciliationBalance(account);
  openDialog(document.querySelector("#accountDialog"), form);
  updateMinimumHelper();
}
async function saveAccount(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const id = document.querySelector("#accountId").value;
  const payload = {
    name: document.querySelector("#accountName").value,
    accountClass: document.querySelector("#accountClass").value,
    accountSubtype: document.querySelector("#accountSubtype").value,
    creditLimit: document.querySelector("#creditLimit").value,
    utilizationWarning: document.querySelector("#utilizationWarning").value,
    minimumBalance: document.querySelector("#minimumBalance").value,
    minimumCautionPercent: document.querySelector("#minimumCautionPercent").value,
    active: document.querySelector("#accountActive").checked,
    pinnedForSelection: document.querySelector("#accountPinnedForSelection").checked
  };
  if (!id) payload.openingBalance = document.querySelector("#openingBalance").value;
  try {
    await api(id ? `/api/accounts/${id}` : "/api/accounts", {
      method: id ? "PATCH" : "POST",
      body: JSON.stringify(payload)
    });
    document.querySelector("#accountDialog").close();
    await loadSettings();
  } catch (error) {
    showFormError(form, error);
  }
}
async function updateMinimumHelper() {
  const helper = document.querySelector("#minimumBalanceHelper");
  const requestId = ++minimumHelperRequest;
  if (document.querySelector("#accountClass").value !== "cash") {
    helper.replaceChildren();
    return;
  }
  const minimumBalance = document.querySelector("#minimumBalance").value,
    minimumCautionPercent = document.querySelector("#minimumCautionPercent").value;
  if (!minimumBalance || minimumCautionPercent === "") {
    helper.replaceChildren();
    return;
  }
  try {
    const result = await api("/api/accounts/minimum-helper", {
      method: "POST",
      body: JSON.stringify({
        minimumBalance,
        minimumCautionPercent
      })
    });
    if (requestId !== minimumHelperRequest) return;
    const lines = result.lines.map((line) => {
      const item = document.createElement("div");
      item.textContent = line;
      return item;
    });
    helper.replaceChildren(...lines);
  } catch (error) {
    if (requestId === minimumHelperRequest) helper.replaceChildren();
  }
}
function setReconciliationBalance(account) {
  document.querySelector("#reconciliationCurrentBalance").textContent = account.accountClass === "credit" ? (account.balanceCents > 0 ? `${dollars(account.balanceCents)} credit` : `${dollars(Math.abs(account.balanceCents))} owed`) : dollars(account.balanceCents);
  document.querySelector("#reconciliationHint").textContent = account.accountClass === "credit" ? "Enter the actual amount currently owed as a positive number." : "Enter the actual current balance.";
}
async function saveReconciliation() {
  const form = document.querySelector("#accountForm"),
    id = document.querySelector("#accountId").value;
  try {
    const result = await api(`/api/accounts/${id}/reconciliation`, {
      method: "POST",
      body: JSON.stringify({
        actualBalance: document.querySelector("#actualBalance").value
      })
    });
    document.querySelector("#actualBalance").value = "";
    const account = accounts.find((item) => String(item.id) === String(id));
    account.balanceCents = result.balanceCents;
    setReconciliationBalance(account);
    document.querySelector("#reconciliationStatus").textContent = "Balance reconciled.";
    await loadReferenceData();
  } catch (error) {
    showFormError(form, error);
  }
}
async function updateUtilizationWarningHelper() {
  const helper = document.querySelector("#utilizationWarningHelper"),
    requestId = ++utilizationHelperRequest,
    creditLimit = document.querySelector("#creditLimit").value,
    utilizationWarning = document.querySelector("#utilizationWarning").value;
  if (document.querySelector("#creditCardFields").hidden || !creditLimit || !utilizationWarning) {
    helper.textContent = "";
    return;
  }
  try {
    const result = await api("/api/accounts/utilization-warning-helper", {
      method: "POST",
      body: JSON.stringify({
        creditLimit,
        utilizationWarning
      })
    });
    if (requestId === utilizationHelperRequest) helper.textContent = result.text;
  } catch (error) {
    if (requestId === utilizationHelperRequest) helper.textContent = "";
  }
}

function renderCategories() {
  const names = new Map(categories.map((category) => [category.id, category.name]));
  const body = document.querySelector("#categoryRows");
  body.replaceChildren();
  for (const category of categories) {
    const row = body.insertRow();
    for (const value of [category.displayOrder, category.name, names.get(category.parentCategoryId) || "—", category.reportingRole === "income" ? "Income" : "Expense", category.active ? "Active" : "Archived"]) row.insertCell().textContent = value;
    const actions = row.insertCell();
    const edit = actionButton("Edit", () => editCategory(category));
    actions.append(edit);
  }
}
function categoryParents(currentId = null) { return categories.filter((category) => category.parentCategoryId === null && String(category.id) !== String(currentId)); }
function newCategory() {
  const form = document.querySelector("#categoryForm");
  form.reset();
  document.querySelector("#categoryId").value = "";
  document.querySelector("#categoryReportingRole").value = "expense";
  document.querySelector("#categoryDialogTitle").textContent = "New Category";
  document.querySelector("#categoryActiveLabel").hidden = true;
  document.querySelector("#deleteCategoryButton").hidden = true;
  setOptions(document.querySelector("#categoryParent"), categoryParents(), "None");
  openDialog(document.querySelector("#categoryDialog"), form);
}
function editCategory(category) {
  const form = document.querySelector("#categoryForm");
  form.reset();
  document.querySelector("#categoryId").value = category.id;
  document.querySelector("#categoryReportingRole").value = category.reportingRole;
  document.querySelector("#categoryName").value = category.name;
  document.querySelector("#categoryDisplayOrder").value = category.displayOrder;
  document.querySelector("#categoryOfferReimbursement").checked = Boolean(category.offerReimbursement);
  document.querySelector("#categoryActive").checked = Boolean(category.active);
  document.querySelector("#categoryDialogTitle").textContent = "Edit Category";
  document.querySelector("#categoryActiveLabel").hidden = false;
  document.querySelector("#deleteCategoryButton").hidden = false;
  setOptions(document.querySelector("#categoryParent"), categoryParents(category.id), "None", category.parentCategoryId);
  openDialog(document.querySelector("#categoryDialog"), form);
}
async function saveCategory(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const id = document.querySelector("#categoryId").value;
  const payload = {
    name: document.querySelector("#categoryName").value,
    reportingRole: document.querySelector("#categoryReportingRole").value,
    parentCategoryId: document.querySelector("#categoryParent").value || null,
    displayOrder: document.querySelector("#categoryDisplayOrder").value,
    active: document.querySelector("#categoryActive").checked,
    offerReimbursement: document.querySelector("#categoryOfferReimbursement").checked
  };
  try {
    await api(id ? `/api/categories/${id}` : "/api/categories", {
      method: id ? "PATCH" : "POST",
      body: JSON.stringify(payload)
    });
    document.querySelector("#categoryDialog").close();
    await loadSettings();
  } catch (error) {
    showFormError(form, error);
  }
}
async function removeEditedCategory() {
  const category = categories.find((item) => String(item.id) === document.querySelector("#categoryId").value);
  if (!category || !window.confirm(`Permanently delete category "${category.name}"? This cannot be undone.`)) return;
  try {
    await api(`/api/categories/${category.id}`, {
      method: "DELETE"
    });
    document.querySelector("#categoryDialog").close();
    await loadSettings();
  } catch (error) {
    window.alert(error.message);
  }
}
function renderTemplates() {
  const {column, ascending} = templateTableSort;
  for (const button of document.querySelectorAll("[data-template-sort]")) {
    const header = button.closest("th");
    const active = button.dataset.templateSort === column;
    if (active) header.setAttribute("aria-sort", ascending ? "ascending" : "descending");
    else header.removeAttribute("aria-sort");
    button.querySelector("span").textContent = active ? (ascending ? " ▲" : " ▼") : "";
  }
  const sortedTemplates = [...templates].sort((left, right) => {
    const leftValue = left[column];
    const rightValue = right[column];
    if (leftValue === null) return rightValue === null ? 0 : 1;
    if (rightValue === null) return -1;
    const comparison = typeof leftValue === "number" ? leftValue - rightValue
      : leftValue.localeCompare(rightValue, undefined, {sensitivity: "base"});
    return ascending ? comparison : -comparison;
  });
  const body = document.querySelector("#templateRows");
  body.replaceChildren();
  for (const template of sortedTemplates) {
    const row = body.insertRow();
    row.dataset.templateId = template.id;
    for (const value of [template.name + (template.active ? "" : " (archived)"), template.accountName || "—", template.categoryName || "—"]) row.insertCell().textContent = value;
    const amount = row.insertCell();
    amount.className = "amount";
    amount.textContent = template.enteredAmountCents === null ? "—" : dollars(template.enteredAmountCents);
    const actions = row.insertCell();
    actions.className = "rowActions";
    const edit = actionButton("Edit", () => editTemplate(template));
    actions.append(edit);
  }
}
async function openTemplateFromTransaction(transaction) {
  try {
    await loadReferenceData();
    if (!offlineMode && !document.querySelector("dialog[open]")) newTemplate(transaction);
  } catch (error) {
    sendNotification(error.message, {color: "red"});
  }
}

function newTemplate(transaction = null) {
  const form = document.querySelector("#templateForm");
  form.reset();
  document.querySelector("#templateId").value = "";
  document.querySelector("#templateDialogTitle").textContent = "New Template";
  document.querySelector("#templateActiveLabel").hidden = true;
  document.querySelector("#deleteTemplateButton").hidden = true;
  const selectableAccounts = activeAccountsWith();
  const selectableCategories = selectableCategoriesWith();
  const accountId = selectableAccounts.find((account) => account.id === transaction?.accountId)?.id;
  const categoryId = selectableCategories.find((category) => category.id === transaction?.categoryId)?.id;
  setAccountOptions(document.querySelector("#templateAccount"), selectableAccounts, "None", accountId);
  setMixedCategoryOptions(document.querySelector("#templateCategory"), selectableCategories, "None", categoryId);
  if (transaction) {
    document.querySelector("#templateDescription").value = transaction.description;
    document.querySelector("#templateAmount").value = transaction.enteredAmountCents ? (transaction.enteredAmountCents / 100).toFixed(2) : "";
  }
  openDialog(document.querySelector("#templateDialog"), form);
}
function editTemplate(template) {
  const form = document.querySelector("#templateForm");
  form.reset();
  document.querySelector("#templateId").value = template.id;
  document.querySelector("#templateName").value = template.name;
  document.querySelector("#templateDescription").value = template.description || "";
  document.querySelector("#templateAmount").value = template.enteredAmountCents === null ? "" : (template.enteredAmountCents / 100).toFixed(2);
  document.querySelector("#templatePrefillAmount").checked = Boolean(template.prefillAmount);
  document.querySelector("#templateActive").checked = Boolean(template.active);
  document.querySelector("#templateDialogTitle").textContent = "Edit Template";
  document.querySelector("#templateActiveLabel").hidden = false;
  document.querySelector("#deleteTemplateButton").hidden = false;
  setAccountOptions(document.querySelector("#templateAccount"), activeAccountsWith(template.accountId), "None", template.accountId);
  setMixedCategoryOptions(document.querySelector("#templateCategory"), selectableCategoriesWith(template.categoryId), "None", template.categoryId);
  openDialog(document.querySelector("#templateDialog"), form);
}
async function saveTemplate(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (form.writeBusy) return;
  const id = document.querySelector("#templateId").value;
  const payload = {
    name: document.querySelector("#templateName").value,
    accountId: document.querySelector("#templateAccount").value,
    description: document.querySelector("#templateDescription").value,
    categoryId: document.querySelector("#templateCategory").value,
    amount: document.querySelector("#templateAmount").value,
    prefillAmount: document.querySelector("#templatePrefillAmount").checked,
    active: document.querySelector("#templateActive").checked
  };
  const button = form.querySelector('button[type="submit"]');
  button.disabled = form.writeBusy = true;
  try {
    await api(id ? `/api/templates/${id}` : "/api/templates", {
      method: id ? "PATCH" : "POST",
      body: JSON.stringify(payload)
    });
    document.querySelector("#templateDialog").close();
    if (currentPath !== "/settings") sendNotification("Template saved.");
    await refreshAfterSave(currentPath === "/settings" ? loadSettings : loadReferenceData, "Template saved. Page couldn’t refresh.");
  } catch (error) {
    showFormError(form, error);
  } finally {
    button.disabled = form.writeBusy = false;
  }
}
async function removeEditedTemplate() {
  const template = templates.find((item) => String(item.id) === String(document.querySelector("#templateId").value));
  if (!template || !window.confirm(`Permanently delete template "${template.name}"? Existing transactions are unaffected.`)) return;
  try {
    await api(`/api/templates/${template.id}`, {
      method: "DELETE"
    });
    document.querySelector("#templateDialog").close();
    await loadSettings();
  } catch (error) {
    window.alert(error.message);
  }
}
async function loadSettings() {
  await loadLedgerName();
  await loadSharing();
  await loadReferenceData();
  renderAccounts();
  renderCategories();
  renderTemplates();
  const [settings, databaseStatus] = await Promise.all([api("/api/settings"), api("/api/system/database-status")]);
  const selected = categories.find((category) => String(category.id) === String(settings.reimbursementCategoryId));
  document.querySelector("#reimbursementCategoryName").textContent = selected?.name || "Not selected";
  setOptions(document.querySelector("#reimbursementCategorySetting"), categories.filter((category) => category.active && category.reportingRole === "income" && !category.parentCategoryId && !category.hasChildren), "Select category", settings.reimbursementCategoryId);
  document.querySelector("#paychecksPerYear").value = settings.paychecksPerYear || "";
  document.querySelector("#suggestionRounding").value = settings.suggestionRoundingCents ? (Number(settings.suggestionRoundingCents) / 100).toFixed(2) : "";
  document.querySelector("#monthlySuggestionWindow").value = settings.monthlySuggestionWindowDays;
  document.querySelector("#quarterlySuggestionWindow").value = settings.quarterlySuggestionWindowMonths;
  document.querySelector("#annualSuggestionWindow").value = settings.annualSuggestionWindowMonths;
  document.querySelector("#integrationTransferDefaultDescription").checked = settings.integrationTransferDefaultDescription === "1";
  document.querySelector("#themeSetting").value = window.readThemePreference();
  document.querySelector("#databaseTransactionCount").textContent = databaseStatus.transactionCount.toLocaleString(browserSession.ledgerPreferences?.locale || "en-US");
  document.querySelector("#databaseAccountCount").textContent = databaseStatus.accountCount.toLocaleString(browserSession.ledgerPreferences?.locale || "en-US");
  document.querySelector("#databaseModifiedLocal").textContent = databaseStatus.modifiedLocal;
  rememberLedgerForms();
}

function completeBudgetTemplates(role) {
  return templates.filter((template) => template.active && template.description
    && template.categoryId && template.enteredAmountCents > 0
    && (!template.accountId || accounts.some((account) => account.id === template.accountId && account.active))
    && categories.some((category) => category.id === template.categoryId && category.active && category.reportingRole === role && !category.hasChildren));
}

let budgetLoadId = 0;
let budgetBackgroundRequest = null;

async function loadBudget({background = false} = {}) {
  const requestId = ++budgetLoadId;
  const ledgerId = browserSession?.ledgerId;
  if (!background) await loadReferenceData({budgetEditor: true});
  const asOf=document.querySelector("#sinkingFundAsOfDate");if(!asOf.value)asOf.value=today;
  const selectedDate = asOf.value;
  const loadedBudget = await api(`/api/budget?date=${encodeURIComponent(selectedDate)}&includeSavingsGoals=true`,
    {background});
  if (requestId !== budgetLoadId || asOf.value !== selectedDate || browserSession?.ledgerId !== ledgerId) return;
  if (background && JSON.stringify(budget) === JSON.stringify(loadedBudget)) return;
  budget = loadedBudget;
  loadedSinkingFundDate = selectedDate;
  document.getElementById("sinkingFundPrintDate").textContent = `As of date: ${loadedSinkingFundDate}`;
  document.querySelector("#budgetSetupMessage").hidden = Boolean(budget.paychecksPerYear);
  document.querySelector("#newSinkingFundButton").disabled = false;
  document.querySelector("#totalReserveTarget").textContent = dollars(budget.totalReserveTargetCents);
  document.querySelector("#totalMonthlySinking").textContent = dollars(budget.totalMonthlyContributionCents);
  document.querySelector("#totalPerPaycheckSinking").textContent = budget.totalPerPaycheckContributionCents === null ? "Set Paychecks Per Year" : dollars(budget.totalPerPaycheckContributionCents);
  document.querySelector("#totalMonthlyRecurring").textContent = dollars(budget.totalMonthlyRecurringCents);
  document.querySelector("#totalFlexibleBudget").textContent = dollars(budget.totalFlexibleCategoryBudgetCents);
  document.querySelector("#totalPlannedPayments").textContent = dollars(budget.totalPlannedCreditPaymentCents);
  document.querySelector("#totalExpectedIncome").textContent = dollars(budget.totalExpectedIncomeCents);
  document.querySelector("#monthlyRequirementTotal").textContent = dollars(budget.monthlyRequirementCents);
  document.querySelector("#requirementMonthlyRecurring").textContent = dollars(budget.totalMonthlyRecurringCents);
  document.querySelector("#requirementFlexible").textContent = dollars(budget.totalFlexibleCategoryBudgetCents);
  document.querySelector("#requirementCreditPayments").textContent = dollars(budget.totalPlannedCreditPaymentCents);
  document.querySelector("#requirementSinking").textContent = dollars(budget.totalMonthlyContributionCents);
  document.querySelector("#requirementIncome").textContent = dollars(budget.totalExpectedIncomeCents);
  renderBudget();
  renderMonthlyRecurring();
  renderFlexibleBudgets();
  renderExpectedIncome();
  renderPlannedPayments();
  renderSavingsGoals();
  if (background) refreshOpenSavingsGoalForms();
  renderComingUp();
  showBudgetSection();
  document.getElementById("printBudgetButton").disabled = false;
}

function savingsGoalMoney(cents) {
  return cents === null ? "Unavailable" : dollars(cents);
}

function savingsGoalAmount(goal, account) {
  const canAllocate = browserSession?.role !== "auditor" && !offlineMode;
  const amount = canAllocate
    ? actionButton(dollars(goal.savedCents), () => openSavingsAllocation(goal, account), "linkButton")
    : document.createTextNode(dollars(goal.savedCents));
  if (canAllocate) amount.setAttribute("aria-label", `Allocate money for ${goal.name}, ${dollars(goal.savedCents)} saved`);
  const line = document.createElement("span");
  line.append(amount, goal.targetCents === null ? " · Target unavailable" : ` of ${dollars(goal.targetCents)}`);
  if (goal.aboveTargetCents) line.append(` · ${dollars(goal.aboveTargetCents)} above target`);
  return line;
}

function savingsGoalPace(goal) {
  if (goal.pastDue) return `Past due · ${dollars(goal.remainingCents)} needed`;
  if (goal.contributions === 1) return `${dollars(goal.paceCents)} needed by ${friendlyCalendarDate(goal.targetDate)}`;
  return goal.paceCents === null ? "—" : `${dollars(goal.paceCents)} / month`;
}

function savingsGoalProgressElement(goal) {
  if (goal.progressPercent == null) return null;
  const progress = document.createElement("div");
  progress.className = "savingsGoalProgressWrap";
  const percentage = `${goal.progressPercent}%`;
  progress.style.setProperty("--savings-goal-progress", percentage);
  const bar = document.createElement("progress");
  bar.className = "savingsGoalProgress";
  bar.max = 100;
  bar.value = goal.progressPercent;
  bar.setAttribute("aria-label", `${goal.name} progress`);
  const label = document.createElement("span");
  label.className = "savingsGoalProgressLabel";
  label.setAttribute("aria-hidden", "true");
  label.textContent = percentage;
  label.dataset.percentage = percentage;
  progress.append(bar, label);
  return progress;
}

const savingsSort = {
  goal: {key: "name", direction: 1}, account: {key: "accountName", direction: 1},
};

function sortedSavingsRows(rows, group) {
  const {key, direction} = savingsSort[group];
  for (const button of document.querySelectorAll(`[data-savings-sort^="${group}:"]`)) {
    const active = button.dataset.savingsSort === `${group}:${key}`;
    button.querySelector("span").textContent = active ? (direction > 0 ? " ▲" : " ▼") : "";
    const heading = button.closest("th");
    if (active) heading.setAttribute("aria-sort", direction > 0 ? "ascending" : "descending");
    else heading.removeAttribute("aria-sort");
  }
  return [...rows].sort((left, right) => {
    const a = left[key], b = right[key];
    if (a == null || b == null) return Number(a == null) - Number(b == null) || String(left.id ?? left.accountId).localeCompare(String(right.id ?? right.accountId), undefined, {numeric: true});
    const compare = typeof a === "string" ? a.localeCompare(b, undefined, {sensitivity: "base"}) : Number(a) - Number(b);
    return compare * direction || String(left.id ?? left.accountId).localeCompare(String(right.id ?? right.accountId), undefined, {numeric: true});
  });
}

function renderSavingsGoals() {
  const summary = budget.savingsGoals;
  if (!summary) return;
  document.querySelector("#savingsGoalCount").textContent = summary.count;
  document.querySelector("#savingsGoalTarget").textContent = savingsGoalMoney(summary.targetCents);
  document.querySelector("#savingsGoalSaved").textContent = dollars(summary.savedCents);
  document.querySelector("#savingsGoalRemaining").textContent = savingsGoalMoney(summary.remainingCents);
  const hideCompleted = document.querySelector("#hideCompletedGoals").checked;
  const goals = sortedSavingsRows(summary.goals.filter((goal) => !(hideCompleted && goal.completed)), "goal");
  const empty = document.querySelector("#savingsGoalsEmpty");
  empty.hidden = goals.length > 0;
  empty.textContent = summary.count ? "All goals are funded." : "No savings goals yet.";
  document.querySelector("#savingsGoalsList").hidden = !goals.length;
  const body = document.querySelector("#savingsGoalRows");
  closeTransactionActionsIn(body);
  body.replaceChildren();
  const accountTotals = new Map(summary.accounts.map((account) => [account.accountId, account]));
  for (const goal of goals) {
    const row = body.insertRow();
    row.classList.toggle("savingsGoalCompleted", goal.completed);
    const name = row.insertCell();
    name.textContent = goal.name;
    if (goal.missingBudgetItems?.length) {
      const hint = document.createElement("div");
      hint.className = "secondaryText";
      hint.textContent = `Unavailable Budget items: ${goal.missingBudgetItems.map((item) => item.name).join(", ")}`;
      name.append(hint);
    }
    row.insertCell().textContent = goal.accountName;
    const saved = row.insertCell();
    saved.className = "amount";
    saved.append(savingsGoalAmount(goal, accountTotals.get(goal.accountId)));
    const progress = savingsGoalProgressElement(goal);
    if (progress) saved.append(progress);
    row.insertCell().textContent = goal.targetDate ? friendlyCalendarDate(goal.targetDate) : "—";
    row.insertCell().textContent = savingsGoalPace(goal);
    for (const enabled of [goal.autoIncoming, goal.coverShortfalls]) {
      const status = row.insertCell();
      status.className = "savingsAutomationState";
      const mark = document.createElement("span");
      mark.setAttribute("aria-hidden", "true");
      mark.textContent = enabled ? "✓" : "—";
      const label = document.createElement("span");
      label.className = "visuallyHidden";
      label.textContent = enabled ? "Enabled" : "Off";
      status.append(mark, label);
    }
    const actions = row.insertCell();
    actions.className = "rowActions goalActionsCell";
    appendRowActions(actions, goal.name, () => [
      ["Edit", () => openSavingsGoal(goal)],
      ["Delete", () => deleteSavingsGoal(goal), {separatorBefore: true, className: "destructiveButton"}],
    ]);
  }
  const accountBody = document.querySelector("#savingsGoalAccountRows");
  accountBody.replaceChildren();
  for (const account of sortedSavingsRows(summary.accounts, "account")) {
    const row = accountBody.insertRow();
    if (account.overAllocated) row.className = "savingsGoalShortfall";
    row.insertCell().textContent = account.accountName;
    for (const value of [account.count, dollars(account.balanceCents), dollars(account.savedCents),
      savingsGoalMoney(account.targetCents), dollars(account.unassignedCents)]) {
      const cell = row.insertCell();
      cell.className = "amount";
      cell.textContent = value;
    }
    if (account.overAllocated) {
      const status = document.createElement("div");
      status.textContent = "Over-allocated";
      row.lastElementChild.append(status);
    }
  }
}

const expandedSavingsAccounts = new Set();
const expandedSimulatorSavingsAccounts = new Set();
let savingsGoalDraft = null;
let savingsAllocationDraft = null;
let savingsTargetPreviewRevision = 0;
let savingsAllocationPreviewRevision = 0;

function appendSavingsAccountDisclosure(row, accountId, accountName, expandedAccounts, idPrefix) {
  const details = document.createElement("tr");
  details.id = `${idPrefix}-${accountId}`;
  details.className = "savingsGoalAccountDetail";
  details.hidden = !expandedAccounts.has(accountId);
  const cell = details.insertCell();
  cell.colSpan = 2;
  const lines = document.createElement("div");
  lines.className = "savingsGoalDetailLines";
  cell.append(lines);

  const disclosure = actionButton(accountName, () => {
    details.hidden = !details.hidden;
    if (details.hidden) expandedAccounts.delete(accountId);
    else expandedAccounts.add(accountId);
    disclosure.setAttribute("aria-expanded", !details.hidden);
  }, "linkButton savingsGoalDisclosure");
  disclosure.dataset.viewControl = "";
  disclosure.setAttribute("aria-controls", details.id);
  disclosure.setAttribute("aria-expanded", !details.hidden);
  row.cells[0].append(disclosure);
  row.after(details);
  return lines;
}

function appendSavingsDetailLine(lines, label, amount, className = "") {
  const line = document.createElement("div");
  line.className = `savingsGoalDetailLine ${className}`.trim();
  const name = document.createElement("span");
  name.append(label);
  const value = document.createElement("span");
  value.className = "amount";
  value.append(amount);
  line.append(name, value);
  lines.append(line);
}

function renderSavingsAccountDetails(row, account, goals) {
  const lines = appendSavingsAccountDisclosure(row, account.accountId, account.accountName,
    expandedSavingsAccounts, "savingsAccountDetails");
  for (const goal of goals) {
    const name = document.createElement("span");
    name.textContent = goal.name;
    const enabled = [goal.autoIncoming && "Auto-add incoming", goal.coverShortfalls && "Cover shortfalls"].filter(Boolean);
    if (enabled.length) {
      const enabledSettings = enabled.join(" and ");
      const marker = document.createElement("span");
      marker.title = `${enabledSettings} enabled\n\n^ = Auto-add incoming\n* = Cover shortfalls`;
      marker.textContent = `${goal.autoIncoming ? "^" : ""}${goal.coverShortfalls ? "*" : ""}`;
      marker.setAttribute("aria-hidden", "true");
      const announcement = document.createElement("span");
      announcement.className = "visuallyHidden";
      announcement.textContent = ` Automation enabled. ${enabledSettings}`;
      name.append(marker, announcement);
    }
    appendSavingsDetailLine(lines, name, savingsGoalAmount(goal, account), goal.completed ? "statusGreen" : "");
  }
  appendSavingsDetailLine(lines, account.overAllocated ? "Unallocated · Over-allocated" : "Unallocated",
    dollars(account.unassignedCents), account.overAllocated ? "statusRed" : "");
  const link = document.createElement("a");
  link.className = "savingsGoalDetailLink";
  if (offlineMode) {
    link.setAttribute("role", "link");
    link.setAttribute("aria-disabled", "true");
  } else link.href = ledgerUrl("/budget#savings-goals");
  link.textContent = "Configure goals in Budget";
  lines.append(link);
}

function renderSavingsGoalAlerts(accounts) {
  const lines = document.querySelector("#savingsGoalsAlertLines");
  if (!lines) return;
  lines.replaceChildren();
  for (const account of accounts) {
    if (!account.overAllocated) continue;
    const line = document.createElement("div");
    line.textContent = `${account.accountName} is over-allocated by ${dollars(account.shortfallCents)}.`;
    lines.append(line);
  }
  document.querySelector("#savingsGoalsBanner").hidden = !lines.childElementCount;
}

function selectedSavingsBudgetKeys() {
  return Array.from(document.querySelectorAll('input[name="savingsGoalBudgetItem"]:checked'), (checkbox) => checkbox.value);
}

function renderSavingsGoalBudgetChoices(goal, selectedKeys = goal?.selectedBudgetKeys ?? []) {
  const container = document.querySelector("#savingsGoalBudgetItemChoices");
  const grouping = document.querySelector("#savingsGoalBudgetGroupBy");
  container.replaceChildren();
  const selected = new Set(selectedKeys);
  const groupByType = grouping.value === "type";
  const accountGroups = new Map(accounts.map((account) => [account.id, {name: account.name, items: [], selectAll: true}]));
  const groups = groupByType ? new Map() : accountGroups;
  const budgetItems = budget?.savingsGoals?.budgetItems ?? [];
  for (const item of budgetItems) {
    const itemType = item.type ?? item.group;
    const accountKey = accountGroups.has(item.accountId) ? item.accountId : null;
    const key = groupByType ? itemType : accountKey;
    if (!groups.has(key)) {
      groups.set(key, {name: groupByType ? itemType : "No linked account", items: [], selectAll: groupByType});
    }
    groups.get(key).items.push(item);
  }
  groups.set("unavailable", {name: "Unavailable items", items: goal?.missingBudgetItems ?? []});
  grouping.closest("label").hidden = budgetItems.length === 0;

  for (const {name, items, selectAll} of groups.values()) {
    if (!items.length) continue;
    const group = document.createElement("fieldset");
    const legend = document.createElement("legend");
    legend.textContent = name;
    group.append(legend);
    const checkboxes = items.map((item) => {
      const label = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.name = "savingsGoalBudgetItem";
      checkbox.value = item.key;
      checkbox.checked = selected.has(item.key);
      checkbox.dataset.errorField = "selectedBudgetKeys";
      const itemName = document.createElement("span");
      itemName.textContent = item.name;
      const detail = groupByType ? accountGroups.get(item.accountId)?.name : item.type ?? item.group;
      if (detail) {
        const description = document.createElement("span");
        description.className = "secondaryText";
        description.textContent = ` · ${detail}`;
        itemName.append(description);
      }
      const amount = document.createElement("span");
      amount.className = "amount";
      amount.textContent = item.monthlyCents == null ? "Unavailable" : dollars(item.monthlyCents);
      label.append(checkbox, itemName, amount);
      group.append(label);
      return checkbox;
    });
    if (selectAll) {
      const heading = document.createElement("label");
      const toggle = document.createElement("input");
      toggle.type = "checkbox";
      toggle.setAttribute("aria-label", groupByType ? `Select all ${name} items` : `Select all for ${name}`);
      heading.append(toggle, name);
      legend.replaceChildren(heading);
      const updateHeading = () => {
        const checkedCount = checkboxes.filter((checkbox) => checkbox.checked).length;
        toggle.checked = checkedCount === checkboxes.length;
        toggle.indeterminate = checkedCount > 0 && !toggle.checked;
      };
      toggle.addEventListener("input", () => {
        for (const checkbox of checkboxes) checkbox.checked = toggle.checked;
      });
      group.addEventListener("input", updateHeading);
      updateHeading();
    }
    container.append(group);
  }
  document.querySelector("#savingsGoalBudgetItemsEmpty").hidden = container.childElementCount > 0;
}

function savingsTargetPayload() {
  const targetType = document.querySelector("#savingsGoalBasis").value;
  const rounding = document.querySelector("#savingsGoalForm").elements.savingsGoalRoundingOption.value;
  return {
    targetBasis: targetType === "fixed" ? "fixed" : "budget",
    fixedTarget: document.querySelector("#savingsGoalFixed").value,
    budgetMonths: document.querySelector("#savingsGoalMonths").value,
    budgetScope: targetType === "selected" ? "selected" : "all",
    selectedBudgetKeys: targetType === "selected" ? selectedSavingsBudgetKeys() : [],
    ignoreExpectedIncome: document.querySelector("#savingsGoalIgnoreIncome").checked,
    rounding: rounding === "custom" ? document.querySelector("#savingsGoalRounding").value : rounding,
  };
}

function showSavingsUnassignedHelper(id, suggestion) {
  const button = document.getElementById(id);
  button.parentElement.hidden = !suggestion;
  button.dataset.inputValue = suggestion?.inputValue ?? "";
  if (suggestion) button.textContent = `Use ${dollars(suggestion.amountCents)} (Unassigned)`;
}

async function previewSavingsTarget({targetChanged = true} = {}) {
  const requestId = ++savingsTargetPreviewRevision;
  const dialog = document.querySelector("#savingsGoalDialog");
  const payload = {
    ...savingsTargetPayload(), accountId: document.querySelector("#savingsGoalAccount").value,
    saved: document.querySelector("#savingsGoalAlreadySaved").value,
    goalId: savingsGoalDraft?.id, revision: savingsGoalDraft?.revision,
  };
  const budgetTarget = payload.targetBasis === "budget";
  document.querySelector("#savingsGoalFixedLabel").hidden = budgetTarget;
  document.querySelector("#savingsGoalFixed").required = !budgetTarget;
  document.querySelector("#savingsGoalBudgetFields").hidden = !budgetTarget;
  document.querySelector("#savingsGoalMonths").required = budgetTarget;
  const selectedBudget = budgetTarget && payload.budgetScope === "selected";
  document.querySelector("#savingsGoalBudgetItems").hidden = !selectedBudget;
  document.querySelector("#savingsGoalIgnoreIncomeLabel").hidden = selectedBudget;
  const customRounding = budgetTarget && dialog.querySelector('input[name="savingsGoalRoundingOption"]:checked').value === "custom";
  const roundingInput = document.querySelector("#savingsGoalRounding");
  document.querySelector("#savingsGoalCustomRounding").hidden = !customRounding;
  roundingInput.disabled = !customRounding;
  roundingInput.required = customRounding;
  const preview = document.querySelector("#savingsGoalTargetPreview");
  const submit = document.querySelector("#savingsGoalSubmit");
  if (submit.form.dataset.saving || submit.form.dataset.goalUnavailable) return;
  showSavingsUnassignedHelper("savingsGoalUseUnassigned");
  const hasCashAccounts = Boolean(document.querySelector("#savingsGoalAccount").options.length);
  if (targetChanged) {
    preview.textContent = "";
    submit.disabled = !hasCashAccounts || (budgetTarget && Boolean(payload.budgetMonths));
  }
  if (budgetTarget ? !payload.budgetMonths : !payload.fixedTarget.trim() || !payload.accountId) return;
  if (selectedBudget && !payload.selectedBudgetKeys.length) {
    preview.textContent = "Choose at least one Budget item.";
    return;
  }
  if (customRounding && !payload.rounding.trim()) return;
  try {
    const result = await api("/api/savings-goals/target-preview", {method: "POST", readOnly: true, body: JSON.stringify(payload)});
    if (requestId !== savingsTargetPreviewRevision || !dialog.open || submit.form.dataset.saving) return;
    showSavingsUnassignedHelper("savingsGoalUseUnassigned", result.unassignedHelper);
    if (!budgetTarget) return;
    if (result.targetCents === null) {
      const missing = result.missingBudgetItems;
      preview.textContent = missing?.length
        ? `Target unavailable. Review Budget items: ${missing.map((item) => item.name).join(", ")}.`
        : "Target unavailable. The monthly budget must produce a positive target.";
      submit.disabled = !hasCashAccounts || !result.canKeepUnavailableTarget;
      return;
    }
    preview.textContent = `${payload.budgetMonths} × ${dollars(result.monthlyBaseCents)} = ${dollars(result.unroundedTargetCents)}`;
    if (result.targetCents !== result.unroundedTargetCents) {
      preview.textContent += ` · Rounded up to ${dollars(result.targetCents)}`;
    }
    submit.disabled = !hasCashAccounts;
  } catch (error) {
    if (budgetTarget && requestId === savingsTargetPreviewRevision && dialog.open) preview.textContent = error.message;
  }
}

function savingsFormValues(form) {
  const fields = [...form.querySelectorAll("input[id], select[id]")].filter((field) => field.id !== "savingsGoalBudgetGroupBy");
  return Object.fromEntries(fields.map((field) => [field.id, field.type === "checkbox" ? field.checked : field.value]));
}

function populateSavingsGoalForm(goal) {
  const form = document.querySelector("#savingsGoalForm");
  const grouping = document.querySelector("#savingsGoalBudgetGroupBy");
  const previousGrouping = grouping.value;
  form.reset();
  grouping.value = previousGrouping;
  document.querySelector("#savingsGoalName").value = goal?.name ?? "";
  document.querySelector("#savingsGoalBasis").value = goal?.budgetScope === "selected" ? "selected" : goal?.targetBasis ?? "fixed";
  document.querySelector("#savingsGoalFixed").value = goal?.fixedTargetValue ?? "";
  document.querySelector("#savingsGoalMonths").value = goal?.budgetMonths ?? "";
  renderSavingsGoalBudgetChoices(goal);
  document.querySelector("#savingsGoalIgnoreIncome").checked = goal?.ignoreExpectedIncome ?? false;
  const roundingOptions = form.elements.savingsGoalRoundingOption;
  const roundingValue = goal?.roundingValue ?? "";
  roundingOptions.value = roundingValue;
  if (roundingOptions.value !== roundingValue) {
    roundingOptions.value = "custom";
    document.querySelector("#savingsGoalRounding").value = roundingValue;
  }
  for (const preset of form.querySelectorAll("[data-rounding-preset]")) {
    preset.textContent = dollars(Number(preset.previousElementSibling.value) * 100);
  }
  document.querySelector("#savingsGoalAlreadySaved").value = goal?.savedValue ?? "";
  document.querySelector("#savingsGoalDate").value = goal?.targetDate ?? "";
  document.querySelector("#savingsGoalAutoIncoming").checked = Boolean(goal?.autoIncoming);
  document.querySelector("#savingsGoalCoverShortfalls").checked = Boolean(goal?.coverShortfalls);
  const cashAccounts = accounts.filter((account) => account.active && account.accountClass === "cash");
  const accountInput = document.querySelector("#savingsGoalAccount");
  accountInput.replaceChildren();
  if (cashAccounts.length) option(accountInput, "", "Choose a cash account");
  for (const account of cashAccounts) option(accountInput, account.id, account.name);
  accountInput.value = goal?.accountId ?? "";
  document.querySelector("#savingsGoalAccountHelp").hidden = cashAccounts.length !== 0;
  document.querySelector("#savingsGoalTitle").textContent = goal ? "Edit Goal" : "New Goal";
  document.querySelector("#savingsGoalSubmit").textContent = goal ? "Save Changes" : "Create Goal";
  form.goalBaseline = savingsFormValues(form);
  form.roundingBaseline = roundingOptions.value;
  form.budgetKeysBaseline = selectedSavingsBudgetKeys().sort().join("|");
}

function openSavingsGoal(goal = null) {
  savingsGoalDraft = goal;
  const form = document.querySelector("#savingsGoalForm");
  form.querySelector("[data-goal-refresh]").textContent = "";
  delete form.dataset.goalUnavailable;
  populateSavingsGoalForm(goal);
  openDialog(document.querySelector("#savingsGoalDialog"), form);
  previewSavingsTarget();
}

function refreshOpenSavingsGoalForms() {
  for (const [form, draft] of [[document.querySelector("#savingsGoalForm"), savingsGoalDraft],
    [document.querySelector("#savingsGoalAllocationForm"), savingsAllocationDraft]]) {
    if (!form.closest("dialog").open || !draft?.id || form.dataset.saving) continue;
    const latest = budget.savingsGoals?.goals.find((goal) => goal.id === draft.id);
    const status = form.querySelector("[data-goal-refresh]");
    if (!latest) {
      ++savingsTargetPreviewRevision;
      ++savingsAllocationPreviewRevision;
      form.dataset.goalUnavailable = "true";
      status.textContent = "This goal was deleted.";
      form.querySelector('[type="submit"]').disabled = true;
      continue;
    }
    if (form.id === "savingsGoalAllocationForm") {
      const already = document.querySelector("#allocationAlready");
      if (latest.revision !== draft.revision) {
        if (already.value === draft.savedValue) already.value = latest.savedValue;
        status.textContent = `Currently saved: ${dollars(latest.savedCents)}.`;
      }
      savingsAllocationDraft = latest;
      previewSavingsAllocation();
    } else {
      if (latest.revision !== draft.revision) {
        const userValues = savingsFormValues(form);
        const changed = Object.entries(userValues).filter(([key, value]) => form.goalBaseline[key] !== value);
        const rounding = form.elements.savingsGoalRoundingOption.value;
        const roundingChanged = rounding !== form.roundingBaseline;
        const budgetKeys = selectedSavingsBudgetKeys().sort();
        const budgetKeysChanged = budgetKeys.join("|") !== form.budgetKeysBaseline;
        populateSavingsGoalForm(latest);
        for (const [key, value] of changed) {
          const field = document.getElementById(key);
          if (field.type === "checkbox") field.checked = value;
          else field.value = value;
        }
        if (roundingChanged) form.elements.savingsGoalRoundingOption.value = rounding;
        if (budgetKeysChanged) renderSavingsGoalBudgetChoices(latest, budgetKeys);
        status.textContent = `Currently saved: ${dollars(latest.savedCents)}.`;
      }
      savingsGoalDraft = latest;
      previewSavingsTarget();
    }
  }
}

async function saveSavingsGoal(event) {
  event.preventDefault();
  if (event.currentTarget.dataset.goalUnavailable) return;
  const goal = savingsGoalDraft;
  const request = {
    ...savingsTargetPayload(), name: document.querySelector("#savingsGoalName").value,
    saved: document.querySelector("#savingsGoalAlreadySaved").value,
    targetDate: document.querySelector("#savingsGoalDate").value,
    accountId: document.querySelector("#savingsGoalAccount").value, revision: goal?.revision,
    autoIncoming: document.querySelector("#savingsGoalAutoIncoming").checked,
    coverShortfalls: document.querySelector("#savingsGoalCoverShortfalls").checked,
  };
  await submitSavingsGoal(event.currentTarget, goal ? `/api/savings-goals/${goal.id}` : "/api/savings-goals",
    goal ? "PUT" : "POST", request, goal ? "Goal saved." : "Goal created.");
}

function savingsAllocationPayload() {
  return {
    alreadyAllocated: document.querySelector("#allocationAlready").value,
    allocate: document.querySelector("#allocationChange").value,
    revision: savingsAllocationDraft.revision,
  };
}

function showSavingsAllocation(values) {
  document.querySelector("#allocationGoalName").textContent = savingsAllocationDraft.name;
  document.querySelector("#allocationAutoIncoming").hidden = !savingsAllocationDraft.autoIncoming;
  document.querySelector("#allocationCoverShortfalls").hidden = !savingsAllocationDraft.coverShortfalls;
  document.querySelector("#allocationAccountName").textContent = savingsAllocationDraft.accountName;
  document.querySelector("#allocationBalance").textContent = dollars(values.balanceCents);
  document.querySelector("#allocationUnassigned").textContent = dollars(values.unassignedCents);
  const target = values.targetCents === null ? " · Target unavailable" : ` of ${dollars(values.targetCents)}`;
  document.querySelector("#allocationTotal").textContent = dollars(values.savedCents) + target;
}

function openSavingsAllocation(goal, account, simulatorRow = null) {
  savingsAllocationPreviewRevision++;
  savingsAllocationDraft = goal;
  const form = document.querySelector("#savingsGoalAllocationForm");
  form.reset();
  delete form.dataset.goalUnavailable;
  form.querySelector("[data-goal-refresh]").textContent = "";
  form.simulatorRow = simulatorRow;
  document.querySelector("#allocationAlready").value = goal.savedValue;
  document.querySelector("#allocationChange").value = simulatorRow?.amount ?? "";
  showSavingsAllocation({...account, targetCents: goal.targetCents, savedCents: goal.savedCents});
  form.querySelector('[type="submit"]').disabled = false;
  openDialog(document.querySelector("#savingsGoalAllocationDialog"), form);
  previewSavingsAllocation();
}

async function previewSavingsAllocation() {
  const requestId = ++savingsAllocationPreviewRevision;
  const form = document.querySelector("#savingsGoalAllocationForm");
  const dialog = form.closest("dialog");
  const button = form.querySelector('[type="submit"]');
  if (form.dataset.saving || form.dataset.goalUnavailable) return;
  showSavingsUnassignedHelper("allocationUseUnassigned");
  button.disabled = true;
  try {
    const result = await api(`/api/savings-goals/${savingsAllocationDraft.id}/allocation-preview`,
      {method: "POST", readOnly: true, body: JSON.stringify(savingsAllocationPayload())});
    if (requestId !== savingsAllocationPreviewRevision || !dialog.open) return;
    showSavingsAllocation(result);
    showSavingsUnassignedHelper("allocationUseUnassigned", result.unassignedHelper);
    showFormError(form, {message: result.validationMessage ?? "", field: result.validationField}, false);
    button.disabled = Boolean(result.validationMessage);
  } catch (error) {
    if (requestId === savingsAllocationPreviewRevision && dialog.open) showFormError(form, error, false);
  }
}

async function saveSavingsAllocation(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const payload = savingsAllocationPayload();
  if (form.simulatorRow) {
    const {planId, rowId} = form.simulatorRow;
    await submitSavingsGoal(form, `/api/simulator/plans/${planId}/rows/${rowId}/savings-goal-allocation`, "PUT",
      {...payload, goalId: savingsAllocationDraft.id},
      (result) => result.executed ? "Allocation saved." : "No change to the goal. Row stays Planned.");
  } else await submitSavingsGoal(form, `/api/savings-goals/${savingsAllocationDraft.id}/allocation`,
    "PUT", payload, "Allocation saved.");
}

async function submitSavingsGoal(form, url, method, payload, message) {
  if (form.dataset.saving || form.dataset.goalUnavailable) return;
  form.dataset.saving = "true";
  const button = form.querySelector('[type="submit"]');
  button.disabled = true;
  try {
    const result = await api(url, {method, body: JSON.stringify(payload)});
    form.closest("dialog").close();
    sendNotification(typeof message === "function" ? message(result) : message);
    if (currentPath === "/simulator") await loadSimulator(simulator.plan.id, preservedSimulatorDrafts());
    else await (currentPath === "/budget" ? loadBudget() : loadDashboard());
  } catch (error) {
    if (form.closest("dialog").open) showFormError(form, error);
    else sendNotification(error.message, "error");
  } finally {
    delete form.dataset.saving;
    button.disabled = Boolean(form.dataset.goalUnavailable);
    if (currentPath === "/budget" && form.closest("dialog").open) {
      try { await loadBudget({background: true}); } catch {}
    }
  }
}

async function deleteSavingsGoal(goal) {
  if (!window.confirm(`Delete "${goal.name}" and return ${dollars(goal.savedCents)} to unassigned in ${goal.accountName}?`)) return;
  try {
    await api(`/api/savings-goals/${goal.id}`, {method: "DELETE", body: JSON.stringify({revision: goal.revision})});
    sendNotification("Goal deleted.");
    await loadBudget();
  } catch (error) {
    sendNotification(error.message, "error");
  }
}

function renderComingUp() {
  const body = document.querySelector("#comingUpRows"); body.replaceChildren();
  for (const item of budget.comingUp) {
    const row = body.insertRow(); row.insertCell().textContent = friendlyCalendarDate(item.date);
    row.insertCell().textContent = item.item; row.insertCell().textContent = item.type;
    appendBudgetAmount(row, item.amountCents);
    const actions = row.insertCell(); actions.className = "rowActions";
    const payment = item.id.startsWith("payment-");
    const plans = payment ? budget.plannedCreditPayments : item.id.startsWith("income-") ? budget.expectedIncomePlans : budget.plans;
    const planId = item.id.slice(item.id.indexOf("-") + 1);
    const plan = plans.find((candidate) => String(candidate.id) === planId);
    actions.append(budgetEntryButton(plan, payment));
  }
  document.querySelector("#comingUpEmpty").hidden = budget.comingUp.length !== 0;
}

function showBudgetSection() {
  const sections = {
    "monthly-recurring": "budgetMonthlyRecurring",
    flexible: "budgetFlexible",
    "payments-income": "budgetPaymentsIncome",
    "sinking-funds": "budgetSinkingFunds",
    "savings-goals": "budgetSavingsGoals",
  };
  const selected = sections[location.hash.slice(1)] ? location.hash.slice(1) : "monthly-recurring";
  if (selected !== "savings-goals") closeTransactionActionsIn(document.querySelector("#savingsGoalRows"));
  for (const [fragment, sectionId] of Object.entries(sections)) {
    document.querySelector(`#${sectionId}`).hidden = fragment !== selected;
    const link = document.querySelector(`.budgetNavigation a[href="#${fragment}"]`);
    if (fragment === selected) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  }
}

function useBudgetFragmentNavigation(event) {
  const link = event.target.closest("a");
  if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault(); window.history.pushState({}, "", `${window.location.pathname}${window.location.search}${link.hash}`); showBudgetSection();
}

const budgetSortValues = {
  budget: {
    nextDate: (plan) => plan.upcomingExpectedDate,
    fund: (plan) => plan.name,
    amount: (plan) => plan.enteredAmountCents,
    setAside: (plan) => plan.monthlyContributionCents,
    targetToday: (plan) => plan.reserveTargetCents,
  },
  monthly: {
    nextDate: (plan) => plan.upcomingExpectedDate,
    expense: (plan) => plan.name,
    amount: (plan) => plan.enteredAmountCents ?? plan.amountCents,
  },
  income: {
    nextDate: (plan) => plan.upcomingExpectedDate,
    income: (plan) => plan.name,
    amount: (plan) => plan.enteredAmountCents,
  },
  payment: {
    nextDate: (plan) => plan.upcomingExpectedDate,
    account: (plan) => plan.accountName,
    description: (plan) => plan.description,
    amount: (plan) => plan.amountCents,
  },
};

function budgetSortState(table, filters = new URLSearchParams(window.location.search)) {
  const sortParam = table === "budget" ? "sort" : `${table}Sort`;
  const directionParam = table === "budget" ? "direction" : `${table}Direction`;
  const selected = filters.get(sortParam);
  const sort = Object.keys(budgetSortValues[table]).includes(selected) ? selected : "nextDate";
  return {sort, direction: filters.get(directionParam) === "desc" ? "desc" : "asc", sortParam, directionParam};
}

function prepareBudgetSort(table) {
  const {sort, direction} = budgetSortState(table);
  for (const button of document.querySelectorAll(`[data-${table}-sort]`)) {
    button.textContent = button.dataset.label + (button.dataset[`${table}Sort`] === sort ? (direction === "asc" ? " ▲" : " ▼") : "");
  }
  const valueFor = budgetSortValues[table][sort];
  const nullsLast = table === "budget";
  return (items) => [...items].sort((left, right) => {
    const leftValue = valueFor(left);
    const rightValue = valueFor(right);
    if (nullsLast && (leftValue === null) !== (rightValue === null)) return leftValue === null ? 1 : -1;
    const comparison = typeof leftValue === "number" ? leftValue - rightValue
      : String(nullsLast ? leftValue ?? "" : leftValue).localeCompare(
        String(nullsLast ? rightValue ?? "" : rightValue), undefined, {sensitivity: "base"}
      );
    const order = comparison === 0 ? String(left.id).localeCompare(String(right.id), undefined, {numeric: true}) : comparison;
    return direction === "asc" ? order : -order;
  });
}

function changeBudgetSort(table, selectedSort, render) {
  const filters = new URLSearchParams(window.location.search);
  const {sort, direction, sortParam, directionParam} = budgetSortState(table, filters);
  const firstDirection = ["amount", "setAside", "targetToday"].includes(selectedSort) ? "desc" : "asc";
  filters.set(sortParam, selectedSort);
  filters.set(directionParam, sort === selectedSort ? (direction === "asc" ? "desc" : "asc") : firstDirection);
  window.history.pushState({}, "", `/budget?${filters}${window.location.hash}`);
  render();
}

function renderBudget() {
  const sortPlans = prepareBudgetSort("budget");
  const sortedPlans = sortPlans(budget.plans.filter((plan) => plan.frequency !== "monthly"));
  const body = document.querySelector("#sinkingFundRows"); body.replaceChildren();
  for (const plan of sortedPlans) {
    const row = body.insertRow();
    if (!plan.active) row.className = "archivedRow";
    const nextDate = row.insertCell(); nextDate.textContent = friendlyCalendarDate(plan.upcomingExpectedDate);
    const frequency = document.createElement("div"); frequency.className = "secondaryText"; frequency.textContent = plan.frequency === "quarterly" ? "Quarterly" : "Yearly"; nextDate.append(frequency);
    row.insertCell().textContent = plan.name + (plan.active ? "" : " (archived)");
    appendBudgetAmount(row, plan.enteredAmountCents);
    const setAside = row.insertCell(); setAside.className = "amount setAsideValues";
    const monthly = document.createElement("div"); monthly.textContent = `Monthly ${dollars(plan.monthlyContributionCents)}`;
    const perPaycheck = document.createElement("div"); perPaycheck.textContent = `Per paycheck ${plan.perPaycheckContributionCents === null ? "—" : dollars(plan.perPaycheckContributionCents)}`;
    setAside.append(monthly, perPaycheck);
    appendBudgetAmount(row, plan.reserveTargetCents);
    appendBudgetPlanActions(row, plan);
  }
}

function renderMonthlyRecurring() {
  const groupBy = document.querySelector("#monthlyRecurringGroupBy").value;
  const sortMonthlyItems = prepareBudgetSort("monthly");
  const appendAggregateRows = (body, groups, labelFor) => {
    body.replaceChildren();
    for (const group of groups) {
      const row = body.insertRow(); row.className = "monthlyRecurringAggregateRow";
      const label = row.insertCell(); label.colSpan = 2; label.textContent = labelFor(group);
      appendBudgetAmount(row, group.amountCents);
      row.insertCell();
      for (const item of sortMonthlyItems(group.items)) {
        const detail = body.insertRow(); detail.className = "monthlyRecurringDetailRow";
        detail.insertCell().textContent = friendlyCalendarDate(item.upcomingExpectedDate);
        detail.insertCell().textContent = item.name;
        appendBudgetAmount(detail, item.amountCents);
        const plan = budget.plans.find((candidate) => candidate.id === item.id);
        appendBudgetPlanActions(detail, plan);
      }
    }
  };
  for (const panel of document.querySelectorAll("[data-monthly-recurring-group]")) {
    panel.hidden = panel.dataset.monthlyRecurringGroup !== groupBy;
  }
  const paymentAccountBody = document.querySelector("#monthlyRecurringPaymentAccountRows");
  appendAggregateRows(paymentAccountBody, budget.monthlyRecurringByPaymentAccount, (item) => item.accountName);
  const categoryBody = document.querySelector("#monthlyRecurringCategoryRows");
  appendAggregateRows(categoryBody, budget.monthlyRecurringByCategory, (item) => `Category: ${item.parentCategoryName ? `${item.parentCategoryName} › ` : ""}${item.categoryName}`);
  const plans = sortMonthlyItems(budget.plans.filter((plan) => plan.frequency === "monthly"));
  renderTemplatePlans("#monthlyRecurringRows", plans, "expense");
}

function appendBudgetAmount(row, cents) {
  const cell = row.insertCell();
  cell.className = "amount";
  cell.textContent = dollars(cents);
}

function renderTemplatePlans(selector, plans, kind) {
  const body = document.querySelector(selector);
  body.replaceChildren();
  for (const plan of plans) {
    const row = body.insertRow();
    if (!plan.active) row.className = "archivedRow";
    row.insertCell().textContent = friendlyCalendarDate(plan.upcomingExpectedDate);
    const name = row.insertCell();
    name.textContent = plan.name + (plan.active ? "" : " (archived)");
    const details = [plan.accountName, plan.categoryName].filter(Boolean).join(" · ");
    if (details) {
      const secondary = document.createElement("div");
      secondary.className = "secondaryText";
      secondary.textContent = details;
      name.append(secondary);
    }
    appendBudgetAmount(row, plan.enteredAmountCents);
    appendBudgetPlanActions(row, plan, kind);
  }
}

function budgetEntryButton(plan, payment) {
  return payment
    ? actionButton("+ Transfer", () => makePlannedPayment(plan), "positiveAction")
    : actionButton("+ Transaction", () => createTransactionFromPlan(plan), "positiveAction");
}

function appendBudgetPlanActions(row, plan, kind = "expense") {
  const editPlan = kind === "payment" ? openPlannedPayment : kind === "income" ? openExpectedIncome : openSinkingFund;
  const actions = row.insertCell();
  if (kind === "expense") actions.className = "rowActions";
  const create = budgetEntryButton(plan, kind === "payment");
  create.disabled = !plan.active;
  actions.append(create, actionButton("Edit", () => editPlan(plan)));
}

async function createTransactionFromPlan(plan) { await newTransaction(plan.templateId); }

function setBudgetTemplateOptions(form, eligibleTemplates, currentId = null) {
  const select = form.querySelector("[data-budget-template-select]");
  const eligibleIds = new Set(eligibleTemplates.map((template) => template.id));
  const choices = templates.filter((template) => template.id === currentId || eligibleIds.has(template.id));
  setOptions(select, [{id: "new", name: "Create new template", active: true}, ...choices], "Select template", currentId);
  form.budgetLinkedTemplateId = currentId;
  const host = form.querySelector("[data-budget-template-editor]");
  if (!host.firstElementChild) host.append(document.querySelector("#budgetTemplateDetails").content.cloneNode(true));
  refreshBudgetTemplateDetails(form);
}

function budgetTemplateValues(fields) {
  const values = Object.fromEntries(["name", "description", "categoryId", "accountId", "amount"]
    .map((name) => [name, fields.namedItem(name).value]));
  return {...values, prefillAmount: fields.namedItem("prefillAmount").checked};
}

function refreshBudgetTemplateDetails(form) {
  const selection = form.querySelector("[data-budget-template-select]").value;
  const host = form.querySelector("[data-budget-template-editor]");
  const editor = host.firstElementChild;
  const creating = selection === "new";
  const template = templates.find((item) => String(item.id) === String(selection));
  editor.hidden = !creating && !template;
  editor.disabled = !creating && (!template?.active || !template.budgetEditVersion);
  if (editor.hidden) return;

  const fields = editor.elements;
  fields.namedItem("name").value = template?.name ?? "";
  fields.namedItem("description").value = template?.description ?? "";
  fields.namedItem("amount").value = template?.amountValue ?? "";
  fields.namedItem("prefillAmount").checked = template ? Boolean(template.prefillAmount) : true;
  setAccountOptions(fields.namedItem("accountId"), activeAccountsWith(template?.accountId), "None", template?.accountId);
  const role = host.dataset.budgetTemplateEditor;
  const validCategories = selectableCategoriesWith(template?.categoryId).filter((category) => category.reportingRole === role);
  setMixedCategoryOptions(fields.namedItem("categoryId"), validCategories, "Select category", template?.categoryId);
  for (const name of ["name", "description", "categoryId", "amount"]) fields.namedItem(name).required = creating;
  editor.querySelector("[data-budget-template-note]").textContent = template && !template.active
    ? "This template is archived."
    : "Changes update the shared template and future transaction defaults.";
  form.budgetTemplateVersion = template?.budgetEditVersion;
  form.budgetTemplateBaseline = JSON.stringify(budgetTemplateValues(fields));
}

function budgetPlanTemplatePayload(form) {
  const selection = form.querySelector("[data-budget-template-select]").value;
  const editor = form.querySelector("[data-budget-template-editor]").firstElementChild;
  const payload = {templateId: selection === "new" ? "" : selection};
  if (editor.hidden || editor.disabled) return payload;
  const values = budgetTemplateValues(editor.elements);
  if (selection === "new" || JSON.stringify(values) !== form.budgetTemplateBaseline) {
    payload.templateDraft = {
      ...values, editVersion: form.budgetTemplateVersion, linkedTemplateId: form.budgetLinkedTemplateId,
    };
  }
  return payload;
}

function openSinkingFund(plan = null) {
  const form = document.querySelector("#sinkingFundForm");
  form.reset();
  document.querySelector("#sinkingFundId").value = plan?.id ?? "";
  document.querySelector("#sinkingFundExpectedDate").value = plan?.expectedDate ?? today;
  document.querySelector("#sinkingFundDialogTitle").textContent = plan ? "Edit Budget Plan" : "New Budget Plan";
  document.querySelector("#sinkingFundSubmitButton").textContent = plan ? "Save" : "Create Plan";
  document.querySelector("#sinkingFundActiveLabel").hidden = !plan;
  document.querySelector("#deleteSinkingFundButton").hidden = !plan;
  let choices = completeBudgetTemplates("expense");
  if (plan) {
    document.querySelector("#sinkingFundFrequency").value = plan.frequency;
    document.querySelector("#sinkingFundActive").checked = Boolean(plan.active);
  } else {
    const used = new Set(budget.plans.filter((item) => item.active).map((item) => item.templateId));
    choices = choices.filter((template) => !used.has(template.id));
  }
  setBudgetTemplateOptions(form, choices, plan?.templateId);
  openDialog(document.querySelector("#sinkingFundDialog"), form);
}

async function saveBudgetItem(event, resource, dialog, id, payload) {
  event.preventDefault();
  const form = event.currentTarget;
  if (form.writeBusy) return;
  const submit = form.querySelector('button[type="submit"]');
  submit.disabled = form.writeBusy = true;
  try {
    await api(id ? `${resource}/${id}` : resource, {
      method: id ? "PATCH" : "POST",
      body: JSON.stringify(payload),
    });
    dialog.close();
    await loadBudget();
  } catch (error) {
    if (dialog.open) showFormError(form, error);
    else sendNotification("Saved. Could not refresh Budget.", {color: "red"});
  } finally {
    submit.disabled = form.writeBusy = false;
  }
}

async function deleteBudgetItem(resource, dialog, id, confirmation) {
  if (id == null || !window.confirm(confirmation)) return;
  try {
    await api(`${resource}/${id}`, {method: "DELETE"});
    dialog.close();
    await loadBudget();
  } catch (error) {
    window.alert(error.message);
  }
}

function saveSinkingFund(event) {
  const id = document.querySelector("#sinkingFundId").value;
  return saveBudgetItem(event, "/api/sinking-funds", document.querySelector("#sinkingFundDialog"), id, {
    ...budgetPlanTemplatePayload(event.currentTarget),
    frequency: document.querySelector("#sinkingFundFrequency").value,
    expectedDate: document.querySelector("#sinkingFundExpectedDate").value,
    active: document.querySelector("#sinkingFundActive").checked,
  });
}

function removeEditedSinkingFund() {
  const plan = budget.plans.find((item) => String(item.id) === String(document.querySelector("#sinkingFundId").value));
  return deleteBudgetItem("/api/sinking-funds", document.querySelector("#sinkingFundDialog"), plan?.id,
    `Permanently delete Budget plan "${plan?.name}"?`);
}

function renderFlexibleBudgets() {
  const body = document.querySelector("#flexibleBudgetRows"); body.replaceChildren();
  for (const item of budget.flexibleBudgets) {
    const row = body.insertRow(); if (!item.active) row.className = "archivedRow";
    row.insertCell().textContent = item.categoryName + (item.active ? "" : " (archived)");
    appendBudgetAmount(row, item.monthlyTargetCents);
    appendBudgetAmount(row, item.suggestionCents);
    row.insertCell().append(actionButton("Edit", () => openFlexibleBudget(item)));
  }
}

function flexibleCategoryOptions(currentId = null) {
  const used = new Set(budget.flexibleBudgets.filter((item) => item.active && item.categoryId !== currentId).map((item) => item.categoryId));
  return budget.flexibleCategories.filter((category) => !used.has(category.id));
}

function updateFlexibleSuggestion() {
  const category = budget.flexibleCategories.find((item) => String(item.id) === String(document.querySelector("#flexibleBudgetCategory").value));
  document.querySelector("#flexibleBudgetSuggestion").textContent = category ? `Three-month suggestion: ${dollars(category.suggestionCents)}` : "";
}

function openFlexibleBudget(item = null) {
  const form = document.querySelector("#flexibleBudgetForm");
  form.reset();
  document.querySelector("#flexibleBudgetId").value = item?.id ?? "";
  document.querySelector("#flexibleBudgetDialogTitle").textContent = item ? "Edit Category Budget" : "New Category Budget";
  document.querySelector("#deleteFlexibleBudgetButton").hidden = !item;
  setOptions(document.querySelector("#flexibleBudgetCategory"), flexibleCategoryOptions(item?.categoryId), "Select category", item?.categoryId);
  if (item) document.querySelector("#flexibleBudgetTarget").value = (item.monthlyTargetCents / 100).toFixed(2);
  updateFlexibleSuggestion();
  openDialog(document.querySelector("#flexibleBudgetDialog"), form);
}

function saveFlexibleBudget(event) {
  const id = document.querySelector("#flexibleBudgetId").value;
  return saveBudgetItem(event, "/api/flexible-budgets", document.querySelector("#flexibleBudgetDialog"), id, {
    categoryId: document.querySelector("#flexibleBudgetCategory").value,
    monthlyTarget: document.querySelector("#flexibleBudgetTarget").value,
  });
}

function removeFlexibleBudget() {
  const item = budget.flexibleBudgets.find((row) => String(row.id) === String(document.querySelector("#flexibleBudgetId").value));
  return deleteBudgetItem("/api/flexible-budgets", document.querySelector("#flexibleBudgetDialog"), item?.id,
    `Permanently delete category budget "${item?.categoryName}"?`);
}

function renderExpectedIncome() {
  const sortIncome = prepareBudgetSort("income");
  renderTemplatePlans("#expectedIncomeRows", sortIncome(budget.expectedIncomePlans), "income");
}

function openExpectedIncome(item = null) {
  const form = document.querySelector("#expectedIncomeForm");
  form.reset();
  document.querySelector("#expectedIncomeId").value = item?.id ?? "";
  document.querySelector("#expectedIncomeDate").value = item?.expectedDate ?? today;
  document.querySelector("#expectedIncomeDialogTitle").textContent = item ? "Edit Expected Income" : "New Expected Monthly Income";
  if (item) document.querySelector("#expectedIncomeActive").checked = Boolean(item.active);
  document.querySelector("#expectedIncomeActiveLabel").hidden = !item;
  document.querySelector("#deleteExpectedIncomeButton").hidden = !item;
  setBudgetTemplateOptions(form, completeBudgetTemplates("income"), item?.templateId);
  openDialog(document.querySelector("#expectedIncomeDialog"), form);
}

function saveExpectedIncome(event) {
  const id = document.querySelector("#expectedIncomeId").value;
  return saveBudgetItem(event, "/api/expected-income-plans", document.querySelector("#expectedIncomeDialog"), id, {
    ...budgetPlanTemplatePayload(event.currentTarget),
    expectedDate: document.querySelector("#expectedIncomeDate").value,
    active: document.querySelector("#expectedIncomeActive").checked,
  });
}

function removeExpectedIncome() {
  const item = budget.expectedIncomePlans.find((row) => String(row.id) === String(document.querySelector("#expectedIncomeId").value));
  return deleteBudgetItem("/api/expected-income-plans", document.querySelector("#expectedIncomeDialog"), item?.id,
    `Permanently delete expected income "${item?.name}"?`);
}

function renderPlannedPayments() {
  const sortPayments = prepareBudgetSort("payment");
  const body = document.querySelector("#plannedPaymentRows");
  body.replaceChildren();
  for (const item of sortPayments(budget.plannedCreditPayments)) {
    const row = body.insertRow();
    if (!item.active) row.className = "archivedRow";
    row.insertCell().textContent = friendlyCalendarDate(item.upcomingExpectedDate);
    const payment = row.insertCell();
    payment.textContent = item.description;
    const account = document.createElement("div");
    account.className = "secondaryText";
    account.textContent = item.accountName + (item.active ? "" : " (archived)");
    payment.append(account);
    appendBudgetAmount(row, item.amountCents);
    appendBudgetPlanActions(row, item, "payment");
  }
}

function creditPaymentAccounts() { return accounts.filter((account) => account.active && account.accountClass === "credit" && ["Credit Card", "Personal Loan"].includes(account.accountSubtype)); }
function openPlannedPayment(item = null) {
  const form = document.querySelector("#plannedPaymentForm");
  form.reset();
  document.querySelector("#plannedPaymentId").value = item?.id ?? "";
  document.querySelector("#plannedPaymentDate").value = item?.expectedDate ?? today;
  document.querySelector("#plannedPaymentDialogTitle").textContent = item ? "Edit Planned Monthly Debt Payment" : "New Planned Monthly Debt Payment";
  setAccountOptions(document.querySelector("#plannedPaymentAccount"), creditPaymentAccounts(), "Select account", item?.accountId);
  if (item) {
    document.querySelector("#plannedPaymentDescription").value = item.description;
    document.querySelector("#plannedPaymentAmount").value = (item.amountCents / 100).toFixed(2);
    document.querySelector("#plannedPaymentActive").checked = Boolean(item.active);
  }
  document.querySelector("#plannedPaymentActiveLabel").hidden = !item;
  document.querySelector("#deletePlannedPaymentButton").hidden = !item;
  openDialog(document.querySelector("#plannedPaymentDialog"), form);
}

function savePlannedPayment(event) {
  const id = document.querySelector("#plannedPaymentId").value;
  return saveBudgetItem(event, "/api/planned-credit-payments", document.querySelector("#plannedPaymentDialog"), id, {
    expectedDate: document.querySelector("#plannedPaymentDate").value,
    accountId: document.querySelector("#plannedPaymentAccount").value,
    description: document.querySelector("#plannedPaymentDescription").value,
    amount: document.querySelector("#plannedPaymentAmount").value,
    active: document.querySelector("#plannedPaymentActive").checked,
  });
}

function removePlannedPayment() {
  const item = budget.plannedCreditPayments.find((row) => String(row.id) === String(document.querySelector("#plannedPaymentId").value));
  return deleteBudgetItem("/api/planned-credit-payments", document.querySelector("#plannedPaymentDialog"), item?.id,
    `Permanently delete planned payment "${item?.description}"?`);
}

function makePlannedPayment(item) {
  newTransfer();
  document.querySelector("#transferToAccount").value = String(item.accountId);
  updateTransferPresentation(false);
  document.querySelector("#transferDescription").value = item.description;
  document.querySelector("#transferAmount").value = (item.amountCents / 100).toFixed(2);
  document.querySelector("#transferDate").value = localCalendarDate();
}

async function saveBudgetSettings(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (form.writeBusy) return;
  showFormError(form, {message: ""});
  form.writeBusy = true;
  try {
    await api("/api/settings/budget", {method: "PUT", body: JSON.stringify({
      paychecksPerYear: document.querySelector("#paychecksPerYear").value,
      suggestionRounding: document.querySelector("#suggestionRounding").value,
      monthlyDays: document.querySelector("#monthlySuggestionWindow").value,
      quarterlyMonths: document.querySelector("#quarterlySuggestionWindow").value,
      annualMonths: document.querySelector("#annualSuggestionWindow").value,
    })});
  } catch (error) { showFormError(form, error); return; }
  finally { form.writeBusy = false; }
  await refreshAfterSave(loadSettings, "Settings saved. Couldn’t refresh.");
}

function applyTheme(theme) {
  window.applyThemePreference(theme);
}

function changeReimbursementCategory() {
  openDialog(document.querySelector("#reimbursementCategoryDialog"), document.querySelector("#reimbursementCategoryForm"));
}

async function saveReimbursementCategory(event) {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    await api("/api/settings/reimbursement-category", {method: "PUT", body: JSON.stringify({categoryId: document.querySelector("#reimbursementCategorySetting").value})});
    document.querySelector("#reimbursementCategoryDialog").close();
    await loadSettings();
  } catch (error) { showFormError(form, error); }
}

let auditRequestSequence = 0;
let auditCurrentPage = 1;

function friendlyAuditTimestamp(timestamp) {
  const parts = String(timestamp ?? "").match(/^(\d{4}-\d{2}-\d{2}) (.+)$/);
  return parts ? `${friendlyCalendarDate(parts[1])} ${parts[2]}` : timestamp;
}

function renderAuditValues(cell, values) {
  if (values === null || values.length === 0) { cell.textContent = "—"; return; }
  for (const item of values) {
    const line = document.createElement("div");
    const label = document.createElement("strong");
    label.textContent = `${item.label}: `;
    const value = /date$/i.test(item.label) && /^\d{4}-\d{2}-\d{2}$/.test(item.value) ? friendlyCalendarDate(item.value) : item.value;
    line.append(label, document.createTextNode(value));
    cell.append(line);
  }
}

async function loadAuditLog() {
  const sequence = ++auditRequestSequence;
  const query = new URLSearchParams(location.search);
  const page = query.get("page") ?? "1";
  const perPage = query.get("perPage") ?? "50";
  const errorMessage = document.querySelector("#auditError");
  const body = document.querySelector("#auditRows");
  document.querySelector("#auditPerPage").value = ["10", "50", "100", "250"].includes(perPage) ? perPage : "50";
  document.querySelector("#auditPrevious").disabled = true;
  document.querySelector("#auditNext").disabled = true;
  errorMessage.textContent = "";
  try {
    if (query.getAll("page").length > 1 || query.getAll("perPage").length > 1) throw new Error("Use one page and one perPage value.");
    const result = await api(`/api/audit-log?${new URLSearchParams({page, perPage})}`);
    if (sequence !== auditRequestSequence || location.hash !== "#audit-log") return;
    body.replaceChildren();
    auditCurrentPage = result.page;
    document.querySelector("#auditPrevious").disabled = !result.hasPrevious;
    document.querySelector("#auditNext").disabled = !result.hasNext;
    document.querySelector("#auditRange").textContent = `${result.start}–${result.end} of ${result.total}`;
    if (String(result.page) !== page) {
      const corrected = new URL(location.href);
      corrected.searchParams.set("page", result.page);
      history.replaceState({}, "", corrected);
    }
    if (!result.rows.length) {
      const cell = body.insertRow().insertCell(); cell.colSpan = 6; cell.textContent = "No audit events recorded.";
    }
    for (const event of result.rows) {
      const row = body.insertRow();
      for (const value of [friendlyAuditTimestamp(event.dateTime), event.user, event.action, event.type]) row.insertCell().textContent = value;
      renderAuditValues(row.insertCell(), event.oldValues);
      renderAuditValues(row.insertCell(), event.newValues);
    }
  } catch (error) {
    if (sequence !== auditRequestSequence || location.hash !== "#audit-log") return;
    body.replaceChildren();
    document.querySelector("#auditRange").textContent = "";
    errorMessage.textContent = error.message;
  }
}

function navigateAuditPage(page) {
  const target = new URL(location.href);
  target.hash = "audit-log";
  target.searchParams.set("page", page);
  target.searchParams.set("perPage", document.querySelector("#auditPerPage").value);
  history.pushState({}, "", target);
  loadAuditLog();
}

function renderMyAccount(account, preserveNameDraft = false) {
  const fullName = [account.firstName, account.lastName].filter(Boolean).join(" ");
  document.querySelector("#accountFullName").textContent = fullName;
  document.querySelector("#accountUsername").textContent = account.username;
  document.querySelector("#signedInAs").textContent = `Signed in as: ${fullName}`;
  if (!preserveNameDraft) {
    document.querySelector("#accountFirstName").value = account.firstName;
    document.querySelector("#accountLastName").value = account.lastName;
  }
  document.querySelector("#accountEditing").hidden = !account.allowAccountSelfService;
  document.querySelector("#changeAccountNameButton").hidden = !account.allowAccountSelfService;
  browserSession.allowAccountSelfService = account.allowAccountSelfService;
  Object.assign(browserSession, {firstName: account.firstName, lastName: account.lastName});
  if (account.csrfToken) browserSession.csrfToken = account.csrfToken;
}

let accountSessionsRequestSequence = 0;
const deviceLabelStatusTimers = {sessions: null, notifications: null};

function renderDeviceClient(cell, device, currentLabel) {
  cell.textContent = (device.label || device.client) + (device.current ? ` — ${currentLabel}` : "");
  if (device.label) {
    const browser = document.createElement("div");
    browser.className = "secondaryText";
    browser.textContent = device.client;
    cell.append(browser);
  }
}

function appendDeviceLabelButton(cell, device, section) {
  const edit = actionButton("Edit Label", () => openDeviceLabelDialog(device, section));
  edit.dataset.viewControl = "true";
  cell.append(" ", edit);
}

function accountSessionTime(timestamp) {
  if (!timestamp) return "Not recorded";
  const date = new Date(timestamp * 1000);
  return Number.isNaN(date.getTime()) ? "Not recorded" : date.toLocaleString();
}

async function loadAccountSessions() {
  const requestSequence = ++accountSessionsRequestSequence;
  const errorMessage = document.querySelector("#accountSessionsError");
  errorMessage.textContent = "";
  try {
    const sessions = await api("/api/account/sessions");
    if (requestSequence !== accountSessionsRequestSequence) return;
    const body = document.querySelector("#accountSessionRows");
    body.replaceChildren();
    for (const session of sessions) {
      const row = body.insertRow();
      if (session.current) row.className = "currentAccountRow";
      renderDeviceClient(row.insertCell(), session, "This session");
      row.insertCell().textContent = session.lastIp || "Unknown";
      row.insertCell().textContent = accountSessionTime(session.signedInAt);
      row.insertCell().textContent = accountSessionTime(session.lastActiveAt);
      const button = actionButton("Log out", () => logoutAccountSessions({id: session.id}, button, session), "destructiveButton");
      button.dataset.viewControl = "true";
      const actions = row.insertCell();
      actions.append(button);
      appendDeviceLabelButton(actions, session, "sessions");
    }
    document.querySelector("#logoutOtherSessions").disabled = !sessions.some((session) => !session.current);
  } catch (error) { if (requestSequence === accountSessionsRequestSequence) errorMessage.textContent = error.message; }
}

async function logoutAccountSessions(selection, button, session) {
  const target = selection.others ? "all your other sessions" : session?.current ? "this session" : `the session for "${session?.label || session?.client || "Unknown client"}"`;
  if (!confirm(`Log out ${target}? Associated notification enrollments will also be removed. You will need to sign in again on the affected sessions.`)) return;
  accountSessionsRequestSequence += 1;
  clearTimeout(deviceLabelStatusTimers.sessions);
  button.disabled = true;
  let refreshed = false;
  document.querySelector("#accountSessionsError").textContent = "";
  document.querySelector("#accountSessionsStatus").textContent = "";
  try {
    const result = await api("/api/account/sessions/logout", {method: "POST", body: JSON.stringify(selection)});
    if (result.loggedOut) {
      try { await OfflineFinance.clear(browserSession?.userId); } catch {}
      location.assign("/sign-in"); return;
    }
    await Promise.all([loadAccountSessions(), loadAccountNotifications()]);
    refreshed = true;
    document.querySelector("#accountSessionsStatus").textContent = selection.others ? "Other sessions logged out." : "Session logged out.";
  } catch (error) { document.querySelector("#accountSessionsError").textContent = error.message; }
  finally { if (button.isConnected && (!selection.others || !refreshed)) button.disabled = false; }
}

let accountNotificationsRequestSequence = 0;

async function loadAccountNotifications(background = false) {
  const requestSequence = ++accountNotificationsRequestSequence;
  const errorMessage = document.querySelector("#accountNotificationsError");
  errorMessage.textContent = "";
  try {
    const enrollments = await api("/api/account/notifications", {background: background === true});
    if (requestSequence !== accountNotificationsRequestSequence) return;
    const body = document.querySelector("#accountNotificationRows");
    body.replaceChildren();
    for (const enrollment of enrollments) {
      const row = body.insertRow();
      if (enrollment.current) row.className = "currentAccountRow";
      renderDeviceClient(row.insertCell(), enrollment, "This device");
      row.insertCell().textContent = enrollment.ledgerName;
      row.insertCell().textContent = {"signed-in": "Signed in", "no-active-session": "No active session"}[enrollment.sessionStatus] || "Unknown";
      const button = actionButton("Disable notifications", () => disableAccountNotifications({id: enrollment.id}, button, enrollment), "destructiveButton");
      button.dataset.viewControl = "true";
      const actions = row.insertCell();
      actions.append(button);
      appendDeviceLabelButton(actions, enrollment, "notifications");
    }
    document.querySelector("#disableAllAccountNotifications").disabled = enrollments.length === 0;
  } catch (error) { if (requestSequence === accountNotificationsRequestSequence) errorMessage.textContent = error.message; }
}

function openDeviceLabelDialog(device, section) {
  const form = document.querySelector("#deviceLabelForm");
  form.reset();
  form.deviceLabelTarget = {id: device.id, section};
  document.querySelector("#deviceLabel").value = device.label || "";
  openDialog(document.querySelector("#deviceLabelDialog"), form);
}

async function saveAccountDeviceLabel(event) {
  event.preventDefault();
  const form = event.currentTarget, button = form.querySelector("button[type='submit']");
  if (form.writeBusy) return;
  const {id, section} = form.deviceLabelTarget;
  const status = document.querySelector(section === "sessions" ? "#accountSessionsStatus" : "#accountNotificationsStatus");
  clearTimeout(deviceLabelStatusTimers[section]);
  status.textContent = "";
  form.writeBusy = true;
  button.disabled = true;
  try {
    await api(`/api/account/${section}/label`, {method: "POST", body: JSON.stringify({id, label: document.querySelector("#deviceLabel").value})});
    document.querySelector("#deviceLabelDialog").close();
    await Promise.all([loadAccountSessions(), loadAccountNotifications()]);
    status.textContent = "Device label saved.";
    deviceLabelStatusTimers[section] = setTimeout(() => {
      if (status.textContent === "Device label saved.") status.textContent = "";
    }, 5000);
  } catch (error) { showFormError(form, error); }
  finally { form.writeBusy = false; button.disabled = false; }
}

async function disableAccountNotifications(selection, button, enrollment) {
  const target = selection.all ? "all your devices across all ledgers" : `"${enrollment?.label || enrollment?.client || "this device"}" in "${enrollment?.ledgerName || "this ledger"}"`;
  if (!confirm(`Disable notifications for ${target}? Re-enabling requires explicit action on each affected device. Already delivered notifications and browser permission will remain.`)) return;
  accountNotificationsRequestSequence += 1;
  clearTimeout(deviceLabelStatusTimers.notifications);
  button.disabled = true;
  let refreshed = false;
  document.querySelector("#accountNotificationsError").textContent = "";
  document.querySelector("#accountNotificationsStatus").textContent = "";
  try {
    await api("/api/account/notifications/disable", {method: "POST", body: JSON.stringify(selection)});
    await loadAccountNotifications();
    refreshed = true;
    if (browserSession?.ledgerId) await refreshPushSettings();
    document.querySelector("#accountNotificationsStatus").textContent = selection.all ? "All notifications disabled." : "Notifications disabled.";
  } catch (error) { document.querySelector("#accountNotificationsError").textContent = error.message; }
  finally { if (button.isConnected && (!selection.all || !refreshed)) button.disabled = false; }
}

async function loadMyAccount() {
  renderMyAccount(await api("/api/account"));
  await Promise.all([loadAccountSessions(), loadAccountNotifications()]);
}

function openAccountNameDialog() {
  if (!browserSession?.allowAccountSelfService) return;
  const form = document.querySelector("#accountNameForm");
  form.reset();
  document.querySelector("#accountFirstName").value = browserSession.firstName;
  document.querySelector("#accountLastName").value = browserSession.lastName;
  document.querySelector("#accountNameStatus").textContent = "";
  openDialog(document.querySelector("#accountNameDialog"), form);
}

function openAccountPasswordDialog() {
  if (!browserSession?.allowAccountSelfService) return;
  const form = document.querySelector("#accountPasswordForm");
  form.reset();
  document.querySelector("#accountPasswordStatus").textContent = "";
  openDialog(document.querySelector("#accountPasswordDialog"), form);
}

async function saveAccountName(event) {
  event.preventDefault();
  const form = event.currentTarget, button = form.querySelector("button[type='submit']");
  button.disabled = true;
  form.querySelector(".formError").textContent = "";
  document.querySelector("#accountNameStatus").textContent = "";
  try {
    renderMyAccount(await api("/api/account/name", {method: "PUT", body: JSON.stringify({firstName: document.querySelector("#accountFirstName").value, lastName: document.querySelector("#accountLastName").value})}));
    document.querySelector("#accountNameDialog").close();
    document.querySelector("#accountNameStatus").textContent = "Name saved.";
    await Promise.all([loadAccountSessions(), loadAccountNotifications()]);
  } catch (error) { showFormError(form, error); }
  finally { button.disabled = false; }
}

async function changeAccountPassword(event) {
  event.preventDefault();
  const form = event.currentTarget, button = form.querySelector("button[type='submit']");
  button.disabled = true;
  form.querySelector(".formError").textContent = "";
  document.querySelector("#accountPasswordStatus").textContent = "";
  try {
    const account = await api("/api/account/password", {method: "POST", body: JSON.stringify({currentPassword: document.querySelector("#accountCurrentPassword").value, newPassword: document.querySelector("#accountNewPassword").value, confirmation: document.querySelector("#accountPasswordConfirmation").value})});
    renderMyAccount(account, true);
    document.querySelector("#accountPasswordDialog").close();
    form.reset();
    document.querySelector("#accountPasswordStatus").textContent = "Password changed. Your other sessions have been logged out.";
    await Promise.all([loadAccountSessions(), loadAccountNotifications()]);
  } catch (error) { showFormError(form, error); }
  finally { button.disabled = false; }
}

function showSettingsSection() {
  const sections = ["my-account", "accounts", "categories", "templates", "budget", "integrations", "ledger-sharing", "audit-log", "system"];
  const requested = location.hash.slice(1);
  const section = sections.includes(requested) && (browserSession?.ledgerId || requested === "my-account") && (requested !== "integrations" || ["owner", "member"].includes(browserSession?.role)) ? requested : "my-account";
  for (const name of sections) {
    const sectionId = name === "my-account" ? "MyAccount" : name === "audit-log" ? "AuditLog" : name === "ledger-sharing" ? "LedgerSharing" : `${name[0].toUpperCase()}${name.slice(1)}`;
    document.querySelector(`#settings${sectionId}`).hidden = name !== section;
    const link = document.querySelector(`.settingsNavigation a[href="#${name}"]`);
    if (name === section) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  }
  if (section === "audit-log") loadAuditLog(); else auditRequestSequence += 1;
}

function useSameTabNavigation(event) {
  const link = event.target.closest("a");
  if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  window.location.assign(link.href);
}

function useSettingsFragmentNavigation(event) {
  const link = event.target.closest("a");
  if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  window.history.pushState({}, "", link.hash);
  showSettingsSection();
}

function bindOverlayEvents() {
  const repositionOverlays = (event) => {
    repositionOpenDescriptionList(event);
    repositionTransactionActions(event);
    positionMoneyKeyboardToolbar(event.type === "resize");
  };
  window.addEventListener("scroll", repositionOverlays, true);
  window.addEventListener("resize", repositionOverlays);
  window.addEventListener("pointerup", (event) => finishDescriptionPress?.(event));
  window.addEventListener("pointercancel", (event) => finishDescriptionPress?.(event));
  window.visualViewport?.addEventListener("scroll", repositionOverlays);
  window.visualViewport?.addEventListener("resize", repositionOverlays);
  document.addEventListener("focusin", () => positionMoneyKeyboardToolbar());
  document.addEventListener("focusout", () => requestAnimationFrame(() => positionMoneyKeyboardToolbar()));
  const dismissTransactionActions = (event) => {
    const actions = openTransactionActions;
    if (actions && !actions.button.contains(event.target) && !actions.panel.contains(event.target)) closeTransactionActions();
  };
  document.addEventListener("click", dismissTransactionActions, true);
  document.addEventListener("focusin", dismissTransactionActions);
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !openTransactionActions) return;
    event.preventDefault();
    closeTransactionActions(true);
  });
  for (const input of document.querySelectorAll("[data-description-type-ahead]")) {
    attachDescriptionTypeAhead(input);
  }
}

function bindDialogEvents() {
  for (const dialog of document.querySelectorAll("dialog")) {
    const form = dialog.querySelector("form");
    const isSaving = () => form?.pendingBusy || form?.writeBusy;
    for (const button of dialog.querySelectorAll("[data-close]")) {
      button.addEventListener("click", () => { if (!isSaving()) dialog.close(); });
    }
    dialog.addEventListener("cancel", (event) => { if (isSaving()) event.preventDefault(); });
    let pointerStartedOnBackdrop = false;
    dialog.addEventListener("pointerdown", (event) => { pointerStartedOnBackdrop = event.target === dialog; });
    dialog.addEventListener("pointerup", (event) => { if (pointerStartedOnBackdrop && event.target === dialog && !isSaving()) dialog.close(); pointerStartedOnBackdrop = false; });
  }
}

async function start() {
  await OfflineFinance.ready;
  browserSession = await api("/api/session");
  bindOverlayEvents();
  await reconcileNotificationPermission();
  try {
    const {snapshots} = await OfflineFinance.available(browserSession.userId);
    for (const snapshot of snapshots) if (!browserSession.ledgers.some((ledger) => ledger.id === snapshot.ledgerId)) await OfflineFinance.clear(browserSession.userId, snapshot.ledgerId);
  } catch {}
  document.querySelector("#signedInAs").textContent = `Signed in as: ${[browserSession.firstName, browserSession.lastName].filter(Boolean).join(" ")}`;
  document.body.dataset.role = browserSession.role;
  document.querySelector("#auditorBanner").hidden = browserSession.role !== "auditor";
  if (browserSession.role === "auditor") applyAuditorControls();
  enhanceMoneyInputs(document);
  new MutationObserver((records) => {
    for (const record of records) for (const node of record.addedNodes) if (node.nodeType === Node.ELEMENT_NODE) { enhanceMoneyInputs(node); preserveLedgerLinks(node); }
  }).observe(document.body, {childList: true, subtree: true});
  const roleLabel = document.createElement("label"); roleLabel.textContent = "Reporting Role "; const roleSelect = document.createElement("select"); roleSelect.id = "categoryReportingRole"; option(roleSelect, "expense", "Expense"); option(roleSelect, "income", "Income"); roleLabel.append(roleSelect); document.querySelector("#categoryName").closest("label").after(roleLabel);
  if (browserSession.role === "auditor") applyAuditorControls();
  const path = currentPath;
  document.querySelector(path === "/pending" ? "#pendingPage" : path === "/transactions" ? "#transactionsPage" : path === "/settings" ? "#settingsPage" : path === "/budget" ? "#budgetPage" : path === "/simulator" ? "#simulatorPage" : "#dashboardPage").hidden = false;
  for (const link of document.querySelectorAll("header a")) if (link.getAttribute("href") === path) link.setAttribute("aria-current", "page");
  bindDialogEvents();
  await showCachedDashboardBalances();
  await initializeLedgerNavigation();
  await loadRecipientInvitations();
  loadRecipientOwnershipTransfers().catch(() => {});
  if (new URLSearchParams(location.search).get("createLedger") === "1") {
    document.querySelector("[data-create-ledger]").click();
    const cleanUrl = new URL(location.href); cleanUrl.searchParams.delete("createLedger"); history.replaceState({}, "", cleanUrl);
  }
  if (path === "/settings") await loadMyAccount();
  if (!browserSession.ledgerId) {
    for (const section of document.querySelectorAll("main > section")) section.hidden = !["noLedgerPage", "recipientInvitations"].includes(section.id);
    document.querySelector("#invitationBanner").hidden = true;
    document.querySelector("#mainNavigation").hidden = true;
    document.querySelector("header .settingsLink").hidden = false;
    if (path === "/settings") {
      document.querySelector("#noLedgerPage").hidden = true;
      document.querySelector("#settingsPage").hidden = false;
      for (const link of document.querySelectorAll(".settingsNavigation a")) link.hidden = link.hash !== "#my-account";
      showSettingsSection();
    }
    return;
  }
  document.querySelector("#pendingForm").hidden = browserSession.role === "auditor";
  const application = await api("/api/application");
  document.querySelector("#applicationVersion").textContent = application.version;
  if (browserSession.ledgerPreferences?.displayCurrency && browserSession.ledgerPreferences.displayCurrency !== "USD") {
    document.querySelector('#amountModeFilter option[value="withinDollar"]').textContent = "Whole-unit range (00–99)";
  }
  if (path === "/transactions") { await loadReferenceData(); await initializeDashboardPeriods(false, true); renderReferenceSelectors(); await loadTransactions(); }
  if (path === "/settings") await loadSettings();
  if (path === "/settings") showSettingsSection();
  if (path === "/budget") await loadBudget();
  if (path === "/simulator") await loadSimulator();
  if (path === "/settings") highlightSettingsTemplate();
  if (path === "/pending" && browserSession.role !== "auditor") { await loadReferenceData(); await loadPendingReview(); }
  if (["owner", "member"].includes(browserSession.role)) {
    if (path === "/settings") await loadIntegrationSecrets();
    await refreshPendingCount();
  }
  if (path === "/") { await loadReferenceData(); await initializeDashboardPeriods(); await loadDashboard(); }
  applicationWorker();
  if (path === "/settings") { await refreshPushSettings(); await refreshOnlineCacheStatus(); }
  lifecycleReady = true;
  scheduleVisibleCheck();
  if (directEntryKind && ["owner", "member"].includes(browserSession.role)) {
    const entryDialog = document.querySelector(`#${directEntryKind}Dialog`);
    entryDialog.addEventListener("close", () => {
      if (window.location.pathname === requestedPath) window.history.replaceState({}, "", ledgerUrl("/"));
    }, {once: true});
    if (directEntryKind === "transfer") newTransfer(); else await newTransaction();
  }
}

document.querySelector("#newTransactionButton").addEventListener("click", () => newTransaction()); document.querySelector("#newTransferButton").addEventListener("click", newTransfer); document.querySelector("#transactionForm").addEventListener("submit", saveTransaction); document.querySelector("#transferForm").addEventListener("submit", saveTransfer);
for (const form of [document.querySelector("#transactionForm"), document.querySelector("#transferForm")]) {
  form.addEventListener("change", (event) => {
    if (event.target.matches("select[id$='Goal']")) event.target.goalChoiceExplicit = event.target.value !== "automatic";
    queueMicrotask(() => {
      refreshEntryGoalChoices(form);
      if (form.id === "transactionForm") updateEntryGoalDirection(form);
    });
  });
}
document.querySelector("#transactionAmount").addEventListener("input", (event) => {
  const form = event.currentTarget.form;
  clearTimeout(form.postingAmountTimer);
  form.postingAmountTimer = setTimeout(() => updateEntryGoalDirection(form), 160);
});
document.querySelector("#sendToSimulatorForm").addEventListener("submit", sendToSimulator);
document.querySelector("#transactionDate").addEventListener("change", () => { if (!document.querySelector("#transactionId").value) refreshTemplateSuggestions(); });
document.querySelector("#showAllTemplates").addEventListener("change", () => refreshTemplateSuggestions());
document.querySelector("#newBulkEntryButton").addEventListener("click", newBulkEntry); document.querySelector("#dashboardBulkEntryButton").addEventListener("click", newBulkEntry); document.querySelector("#bulkEntryForm").addEventListener("submit", saveBulkEntry);
document.querySelector("#transferToAccount").addEventListener("change", () => updateTransferPresentation(true));
document.querySelector("#transferFromAccount").addEventListener("change", () => updateTransferPresentation(false));
document.querySelector("#filterForm").addEventListener("submit", applyTransactionFilterForm); document.querySelector("#periodFilter").addEventListener("change", (event) => { const custom = event.target.value === "custom"; document.querySelector("#transactionCustomDates").hidden = !custom; document.querySelector("#startDateFilter").disabled = !custom; document.querySelector("#endDateFilter").disabled = !custom; });
document.querySelector("#amountModeFilter").addEventListener("change", updateAmountFilterPresentation);
document.getElementById("exportTransactionsCsvButton").addEventListener("click", exportTransactionsCsv);
document.getElementById("printTransactionsButton").addEventListener("click", () => window.print());
document.getElementById("transactionFiltersToggle").addEventListener("click", (event) => {
  setTransactionFiltersExpanded(event.currentTarget.getAttribute("aria-expanded") === "false");
});
for (const button of document.querySelectorAll("[data-sort]")) button.addEventListener("click", sortTransactions);
for (const [table, render] of Object.entries({
  budget: renderBudget, monthly: renderMonthlyRecurring, income: renderExpectedIncome, payment: renderPlannedPayments,
})) {
  for (const button of document.querySelectorAll(`[data-${table}-sort]`)) {
    button.addEventListener("click", () => changeBudgetSort(table, button.dataset[`${table}Sort`], render));
  }
}
document.querySelector("#newAccountButton").addEventListener("click", newAccount); document.querySelector("#accountForm").addEventListener("submit", saveAccount);document.querySelector("#reconcileAccountButton").addEventListener("click",saveReconciliation); document.querySelector("#newCategoryButton").addEventListener("click", newCategory); document.querySelector("#categoryForm").addEventListener("submit", saveCategory); document.querySelector("#accountClass").addEventListener("change", () => updateAccountSubtypeOptions()); document.querySelector("#accountSubtype").addEventListener("change", updateCreditLimitVisibility);
for (const button of document.querySelectorAll("[data-template-sort]")) {
  button.addEventListener("click", () => {
    const column = button.dataset.templateSort;
    const ascending = column === templateTableSort.column ? !templateTableSort.ascending : column !== "enteredAmountCents";
    templateTableSort = {column, ascending};
    renderTemplates();
  });
}
document.querySelector("#newTemplateButton").addEventListener("click", () => newTemplate()); document.querySelector("#templateForm").addEventListener("submit", saveTemplate); document.querySelector("#transactionTemplate").addEventListener("change", applyTransactionTemplate);
document.querySelector("#deleteCategoryButton").addEventListener("click", removeEditedCategory);
document.querySelector("#deleteTemplateButton").addEventListener("click", removeEditedTemplate);
document.querySelector("#changeReimbursementCategoryButton").addEventListener("click", changeReimbursementCategory);
document.querySelector("#reimbursementCategoryForm").addEventListener("submit", saveReimbursementCategory);
document.querySelector("#newSavingsGoalButton").addEventListener("click", () => openSavingsGoal());
document.querySelector("#hideCompletedGoals").addEventListener("change", renderSavingsGoals);
for (const button of document.querySelectorAll("[data-savings-sort]")) button.addEventListener("click", () => {
  const [group, key] = button.dataset.savingsSort.split(":");
  const sort = savingsSort[group];
  savingsSort[group] = {key, direction: sort.key === key ? -sort.direction : 1};
  renderSavingsGoals();
});
document.querySelector("#savingsGoalForm").addEventListener("submit", saveSavingsGoal);
document.querySelector("#savingsGoalBasis").addEventListener("change", previewSavingsTarget);
const savingsGoalBudgetGroupBy = document.querySelector("#savingsGoalBudgetGroupBy");
savingsGoalBudgetGroupBy.addEventListener("change", () => {
  renderSavingsGoalBudgetChoices(savingsGoalDraft, selectedSavingsBudgetKeys());
});
document.querySelector("#savingsGoalBudgetFields").addEventListener("input", (event) => {
  if (event.target !== savingsGoalBudgetGroupBy) previewSavingsTarget();
});
document.querySelector("#savingsGoalFixed").addEventListener("input", previewSavingsTarget);
document.querySelector("#savingsGoalAlreadySaved").addEventListener("input", () => previewSavingsTarget({targetChanged: false}));
document.querySelector("#savingsGoalAccount").addEventListener("change", () => previewSavingsTarget({targetChanged: false}));
for (const button of document.querySelectorAll("[data-savings-fill-input]")) {
  button.addEventListener("click", () => {
    if (!button.dataset.inputValue) return;
    const input = document.getElementById(button.dataset.savingsFillInput);
    input.value = button.dataset.inputValue;
    input.focus();
    input.dispatchEvent(new Event("input", {bubbles: true}));
  });
}
document.querySelector("#savingsGoalAllocationForm").addEventListener("submit", saveSavingsAllocation);
document.querySelector("#allocationAlready").addEventListener("input", previewSavingsAllocation);
document.querySelector("#allocationChange").addEventListener("input", previewSavingsAllocation);
document.querySelector("#newSinkingFundButton").addEventListener("click", () => openSinkingFund());
document.querySelector("#monthlyRecurringGroupBy").addEventListener("change", renderMonthlyRecurring);
document.querySelector("#sinkingFundForm").addEventListener("submit", saveSinkingFund);
document.querySelector("#deleteSinkingFundButton").addEventListener("click", removeEditedSinkingFund);
document.querySelector("#newFlexibleBudgetButton").addEventListener("click", () => openFlexibleBudget());
document.querySelector("#flexibleBudgetCategory").addEventListener("change", updateFlexibleSuggestion);
document.querySelector("#flexibleBudgetForm").addEventListener("submit", saveFlexibleBudget);
document.querySelector("#deleteFlexibleBudgetButton").addEventListener("click", removeFlexibleBudget);
document.querySelector("#newExpectedIncomeButton").addEventListener("click", () => openExpectedIncome());
document.querySelector("#expectedIncomeForm").addEventListener("submit", saveExpectedIncome);
document.querySelector("#deleteExpectedIncomeButton").addEventListener("click", removeExpectedIncome);
document.querySelector("#newPlannedPaymentButton").addEventListener("click", () => openPlannedPayment());
document.querySelector("#plannedPaymentForm").addEventListener("submit", savePlannedPayment);
document.querySelector("#deletePlannedPaymentButton").addEventListener("click", removePlannedPayment);
document.querySelector("#budgetSettingsForm").addEventListener("submit", saveBudgetSettings);
document.addEventListener("input", (event) => {
  const control = event.target;
  if (!control.hasAttribute("data-server-invalid")) return;
  const status = document.getElementById(control.getAttribute("aria-errormessage"));
  clearInvalidField(control);
  if (status) status.textContent = "";
});
function refreshSinkingFundDate(){const value=document.querySelector("#sinkingFundAsOfDate").value;if(value&&value!==loadedSinkingFundDate)loadBudget();}
document.querySelector("#sinkingFundAsOfDate").addEventListener("change",refreshSinkingFundDate);
document.querySelector("#sinkingFundAsOfDate").addEventListener("blur",refreshSinkingFundDate);
document.querySelector("#sinkingFundAsOfDate").addEventListener("keydown",(event)=>{if(event.key==="Enter"){event.preventDefault();refreshSinkingFundDate();}});
document.querySelector("#minimumBalance").addEventListener("input",updateMinimumHelper);
document.querySelector("#minimumCautionPercent").addEventListener("input",updateMinimumHelper);document.querySelector("#creditLimit").addEventListener("input",updateUtilizationWarningHelper);document.querySelector("#utilizationWarning").addEventListener("input",updateUtilizationWarningHelper);document.querySelector("#deleteTransactionButton").addEventListener("click",removeEditedTransaction);document.querySelector("#deleteTransferButton").addEventListener("click",removeEditedTransfer);const temporaryNotification=document.querySelector("#temporaryNotification");temporaryNotification.addEventListener("mouseenter",pauseNotificationTimer);temporaryNotification.addEventListener("mouseleave",resumeNotificationTimer);temporaryNotification.addEventListener("focusin",pauseNotificationTimer);temporaryNotification.addEventListener("focusout",resumeNotificationTimer);document.querySelector("#temporaryNotificationClose").addEventListener("click",closeNotification);
document.querySelector("#themeSetting").addEventListener("change", (event) => applyTheme(event.target.value));
document.querySelector("#mainNavigation").addEventListener("click", useSameTabNavigation);
document.querySelector("#refreshAccountNotifications").addEventListener("click", loadAccountNotifications);
document.querySelector("#disableAllAccountNotifications").addEventListener("click", (event) => disableAccountNotifications({all: true}, event.currentTarget));
document.querySelector("#refreshAccountSessions").addEventListener("click", loadAccountSessions);
document.querySelector("#logoutOtherSessions").addEventListener("click", (event) => logoutAccountSessions({others: true}, event.currentTarget));
document.querySelector("#deviceLabelForm").addEventListener("submit", saveAccountDeviceLabel);
document.querySelector("#changeAccountNameButton").addEventListener("click", openAccountNameDialog);
document.querySelector("#changeAccountPasswordButton").addEventListener("click", openAccountPasswordDialog);
document.querySelector("#accountPasswordDialog").addEventListener("close", () => document.querySelector("#accountPasswordForm").reset());
document.querySelector("#accountNameForm").addEventListener("submit", saveAccountName);
document.querySelector("#accountPasswordForm").addEventListener("submit", changeAccountPassword);
document.querySelector(".settingsNavigation").addEventListener("click", useSettingsFragmentNavigation);
document.getElementById("printBudgetButton").addEventListener("click", () => window.print());
document.querySelector(".budgetNavigation").addEventListener("click", useBudgetFragmentNavigation);
const transactionCategory = document.querySelector("#transactionCategory");
transactionCategory.addEventListener("invalid", () => showTransactionCategoryError("Choose a category."));
transactionCategory.addEventListener("change", () => {
  showTransactionCategoryError();
  updateReimbursementAvailability();
});
document.querySelector("#alsoLogReimbursement").addEventListener("change", updateReimbursementFields);
document.querySelector("#dashboardTransactionButton").addEventListener("click", () => newTransaction()); document.querySelector("#dashboardTransferButton").addEventListener("click", newTransfer); document.querySelector("#hideZeroBalances").addEventListener("change", loadDashboard); document.querySelector("#dashboardPeriod").addEventListener("change", () => { if (!updateDashboardCustomDates()) loadDashboard(); }); document.querySelector("#dashboardStartDate").addEventListener("change", () => { if (document.querySelector("#dashboardEndDate").value) loadDashboard(); }); document.querySelector("#dashboardEndDate").addEventListener("change", () => { if (document.querySelector("#dashboardStartDate").value) loadDashboard(); });
const dashboardSpendingToggle = document.getElementById("dashboardSpendingToggle");
dashboardSpendingToggle.addEventListener("click", () => {
  showDashboardSpendingValue(dashboardSpendingToggle, dashboardSpendingToggle.dataset.showExact !== "true");
});
for (const id of ["dashboardPeriod", "dashboardStartDate", "dashboardEndDate"]) {
  document.getElementById(id).addEventListener("change", () => {
    if (!dashboardSpendingToggle.hidden) showDashboardSpendingValue(dashboardSpendingToggle, false);
  });
}
document.querySelector("#dashboardBreakdown").addEventListener("change", (event) => { showDashboardBreakdown(event.target.value); cacheDashboard(); });
document.querySelector("#newSimulatorPlanButton").addEventListener("click",()=>openSimulatorPlanDialog("new"));
document.querySelector("#emptyNewSimulatorPlanButton").addEventListener("click",()=>openSimulatorPlanDialog("new"));
document.querySelector("#duplicateSimulatorPlanButton").addEventListener("click",()=>openSimulatorPlanDialog("duplicate"));
document.querySelector("#editSimulatorPlanButton").addEventListener("click",()=>openSimulatorPlanDialog("edit"));
document.querySelector("#printSimulatorButton").addEventListener("click", () => window.print());
window.addEventListener("beforeprint", prepareSimulatorPrint);
window.addEventListener("beforeprint", prepareReportPrint);
window.addEventListener("afterprint", () => {
  for (const value of document.querySelectorAll(".printValue")) value.remove();
});
document.querySelector("#deleteSimulatorPlanButton").addEventListener("click",removeSimulatorPlan);
document.querySelector("#deleteExecutedSimulatorRowsButton").addEventListener("click",removeExecutedSimulatorRows);
document.querySelector("#simulatorPlanDialogForm").addEventListener("submit",createSimulatorPlanFromDialog);
document.querySelector("#simulatorRowForm").addEventListener("submit",saveSimulatorExecutionState);
document.querySelector("#deleteSimulatorRowButton").addEventListener("click",async()=>{const form=document.querySelector("#simulatorRowForm");const rowId=document.querySelector("#simulatorEditRowId").value;let message=form.dataset.rowType==="buffer"?"Permanently delete this Buffer row?":"Permanently delete this Simulator row?";if(form.dataset.hasLinkedLedger==="true")message+=" The linked ledger event will not be deleted.";if(!confirm(message))return;await api(`/api/simulator/plans/${simulator.plan.id}/rows/${rowId}`,{method:"DELETE"});document.querySelector("#simulatorRowDialog").close();await loadSimulator(simulator.plan.id);});
document.querySelector("#transactionDialog").addEventListener("close",()=>{simulatorRecordingRowId=null;});
document.querySelector("#transferDialog").addEventListener("close",()=>{simulatorRecordingRowId=null;});
document.querySelector("#excludeBufferFromProjectedBalances").addEventListener("change",renderSimulatorResults);
document.querySelector("#simulatorPlanSelect").addEventListener("change",async(event)=>{if(activeSimulatorDirtyRows().length&&!confirm("Discard unsaved worksheet row edits?")){event.target.value=simulator.plan.id;return;}const nextUrl=new URL(window.location.href);nextUrl.searchParams.set("plan",event.target.value);history.pushState({},"",`${nextUrl.pathname}${nextUrl.search}${nextUrl.hash}`);await loadSimulator();});
window.addEventListener("beforeunload",warnSimulatorUnsaved);
window.addEventListener("popstate", () => { if (currentPath === "/transactions") loadTransactions(); if (currentPath === "/budget" && budget) { renderBudget(); renderMonthlyRecurring(); renderExpectedIncome(); renderPlannedPayments(); showBudgetSection(); } if (currentPath === "/settings") showSettingsSection(); if (currentPath === "/simulator") loadSimulator(); });
window.addEventListener("hashchange", () => { if (currentPath === "/settings") showSettingsSection(); if (currentPath === "/budget") showBudgetSection(); });
function applyAuditorControls() {
  document.querySelector("#filterForm button[type='submit']").dataset.viewControl = "true";
  for (const control of document.querySelectorAll("#settingsPage input, #settingsPage select, dialog input, dialog select")) {
    if (!control.closest("#settingsMyAccount, [data-account-dialog]") && !["themeSetting", "auditPerPage", "hideCompletedGoals"].includes(control.id)) control.disabled = true;
  }
}

function renderAuditorWorksheet() {
  const body = document.querySelector("#simulatorRows");
  body.replaceChildren();
  for (const savedRow of simulator.plan.rows) {
    const row = body.insertRow();
    const accountName = (id) => accounts.find((account) => account.id === id)?.name || "—";
    const accountNames = savedRow.fromAccountId && savedRow.toAccountId ? `${accountName(savedRow.fromAccountId)} → ${accountName(savedRow.toAccountId)}` : accountName(savedRow.fromAccountId || savedRow.toAccountId);
    const goalAllocation = savedRow.rowType === "goalAllocation";
    const type = goalAllocation ? "Goal Allocation" : savedRow.rowType;
    for (const value of [type + (savedRow.executed ? " (Executed)" : ""), "—",
      goalAllocation ? savedRow.goalAccountName || "Goal unavailable" : accountNames,
      savedRow.label || "—", dollars(savedRow.effectiveAmountCents ?? savedRow.amountCents ?? 0), "—"]) row.insertCell().textContent = value;
  }
}

async function loadIntegrationSecrets() {
  const secrets = await api("/api/integration-secrets");
  const body = document.querySelector("#integrationSecretRows");
  body.replaceChildren();
  for (const secret of secrets) {
    const row = body.insertRow();
    const labelCell = row.insertCell(); labelCell.textContent = secret.label;
    if (secret.creatorUsername) { const creator = document.createElement("div"); creator.className = "secondaryText"; creator.textContent = `Added by: ${secret.creatorUsername}`; labelCell.append(creator); }
    const value = row.insertCell(); value.textContent = "••••••••"; value.className = "integrationSecretValue";
    row.insertCell().textContent = secret.status;
    const actions = row.insertCell();
    const reveal = actionButton("Reveal", async () => {
      try {
        if (reveal.textContent === "Hide") { value.textContent = "••••••••"; reveal.textContent = "Reveal"; }
        else { value.textContent = (await api(`/api/integration-secrets/${secret.id}/reveal`, {method: "POST"})).secret; reveal.textContent = "Hide"; }
      } catch (error) { document.querySelector("#integrationSecretStatus").textContent = error.message; }
    });
    const copy = actionButton("Copy", async () => {
      try {
        const result = await api(`/api/integration-secrets/${secret.id}/reveal`, {method: "POST"});
        if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(result.secret);
        else {
          const copyInput = document.createElement("textarea"); copyInput.value = result.secret;
          document.body.append(copyInput); copyInput.select();
          const copied = document.execCommand("copy"); copyInput.remove(); copy.focus();
          if (!copied) throw new Error("Copy unavailable. Reveal and copy the secret manually.");
        }
        document.querySelector("#integrationSecretStatus").textContent = "Secret copied.";
      } catch (error) { document.querySelector("#integrationSecretStatus").textContent = error.message; }
    });
    const editLabel = actionButton("Edit Label", async () => {
      const label = window.prompt("Integration label:", secret.label);
      if (label === null) return;
      try {
        await api(`/api/integration-secrets/${secret.id}`, {method: "PATCH", body: JSON.stringify({label})});
        await loadIntegrationSecrets();
        document.querySelector("#integrationSecretStatus").textContent = "Integration label updated.";
      } catch (error) { document.querySelector("#integrationSecretStatus").textContent = error.message; }
    });
    actions.append(editLabel, " ", reveal, " ", copy);
    if (!secret.revoked) {
      const toggle = actionButton(secret.active ? "Disable" : "Enable", async () => {
        toggle.disabled = true;
        try {
          await api(`/api/integration-secrets/${secret.id}/state`, {method: "POST", body: JSON.stringify({enabled: !secret.active})});
          await loadIntegrationSecrets();
        } catch (error) { document.querySelector("#integrationSecretStatus").textContent = error.message; toggle.disabled = false; }
      });
      actions.append(" ", toggle);
      const revoke = actionButton("Revoke", async () => {
        if (!confirm(`Revoke "${secret.label}"? Existing proposals remain reviewable.`)) return;
        try { await api(`/api/integration-secrets/${secret.id}`, {method: "DELETE"}); await loadIntegrationSecrets(); }
        catch (error) { document.querySelector("#integrationSecretStatus").textContent = error.message; }
      });
      actions.append(" ", revoke);
    }
  }
}

async function refreshPendingCount() {
  if (!["owner", "member"].includes(browserSession?.role)) return;
  if (pendingCountPromise) return pendingCountPromise;
  const ledgerId = browserSession.ledgerId;
  pendingCountPromise = (async () => {
    const result = await api("/api/pending/status", {background: true});
    if (ledgerId !== browserSession.ledgerId) return;
    for (const reviewButton of document.querySelectorAll("#reviewPendingButton, #dashboardReviewPendingButton")) {
      reviewButton.textContent = `Review Pending (${result.count})`;
      reviewButton.classList.toggle("statusYellow", result.count > 0);
      reviewButton.disabled = result.count === 0;
    }
    const storageKey = `npfPending:${browserSession.userId}:${ledgerId}`;
    if (knownPendingIds === null) {
      try {
        const saved = JSON.parse(sessionStorage.getItem(storageKey));
        if (Array.isArray(saved)) knownPendingIds = new Set(saved);
      } catch {}
    }
    const hasNew = knownPendingIds !== null && result.ids.some((id) => !knownPendingIds.has(id));
    knownPendingIds = new Set(result.ids);
    try { sessionStorage.setItem(storageKey, JSON.stringify(result.ids)); } catch {}
    if (hasNew) {
      pendingToastVisible = true;
      sendNotification(currentPath === "/pending" ? "New Pending items received. Refresh to view." : "New Pending items received.", {color: "yellow", pending: true});
      document.querySelector("#pendingNotificationAction").textContent = currentPath === "/pending" ? "Refresh to view" : "Review";
    }
  })();
  try { return await pendingCountPromise; } finally { pendingCountPromise = null; }
}

async function refreshDashboardOnReturn(background = false) {
  if (dashboardRefreshPromise) return dashboardRefreshPromise;
  dashboardRefreshPromise = (async () => {
    await initializeDashboardPeriods(background === true);
    await loadDashboard(background === true);
  })();
  try { await dashboardRefreshPromise; }
  catch (error) {
    dashboardRefreshLabel("Couldn't refresh");
    document.querySelector("#dashboardRefreshRetry").hidden = false;
  } finally { dashboardRefreshPromise = null; }
}

async function checkVisiblePage(returned = false) {
  if (!lifecycleReady || document.visibilityState !== "visible") return;
  const previousPolicy = OfflineFinance.policy;
  await OfflineFinance.refreshPolicy();
  if (!OfflineFinance.policy.pwaOfflineEnabled) clearCachedDashboardBalances();
  if (offlineMode) {
    await recoverOffline();
    if (offlineMode && !OfflineFinance.policy.pwaOfflineEnabled) { offlineSnapshot = null; await showOfflineDashboard(null); }
    return;
  }
  if (currentPath === "/settings" && (previousPolicy.pwaOfflineEnabled !== OfflineFinance.policy.pwaOfflineEnabled || previousPolicy.pushNotificationsEnabled !== OfflineFinance.policy.pushNotificationsEnabled)) {
    await refreshPushSettings(); await refreshOnlineCacheStatus();
  }
  await checkOwnershipTransfers();
  try { await refreshPendingCount(); } catch { /* Keep the last confirmed count until the next check. */ }
  if (currentPath === "/budget" && browserSession?.ledgerId && !budgetBackgroundRequest) {
    budgetBackgroundRequest = loadBudget({background: true}).catch(() => {}).finally(() => { budgetBackgroundRequest = null; });
  }
  if (currentPath === "/") {
    try {
      const calendar = await api("/api/calendar", {background: true});
      if (returned || calendar.currentDate !== dashboardCurrentDate) await refreshDashboardOnReturn(true);
    } catch {
      dashboardRefreshLabel("Couldn't refresh");
      document.querySelector("#dashboardRefreshRetry").hidden = false;
    }
  }
}

function scheduleVisibleCheck() {
  clearInterval(visibleCheckTimer);
  if (document.visibilityState === "visible") visibleCheckTimer = setInterval(() => checkVisiblePage(), 60000);
}

document.addEventListener("visibilitychange", () => {
  scheduleVisibleCheck();
  if (document.visibilityState === "visible") {
    reconcileNotificationPermission();
    checkVisiblePage(true);
  }
});
document.querySelector("#dashboardRefreshRetry").addEventListener("click", refreshDashboardOnReturn);
document.getElementById("printDashboardButton").addEventListener("click", () => window.print());
document.querySelector("#dashboardReviewPendingButton").addEventListener("click", () => location.assign(ledgerUrl("/pending")));
document.querySelector("#pendingNotificationAction").addEventListener("click", async () => {
  if (currentPath !== "/pending") { closeNotification(); location.assign(ledgerUrl("/pending")); return; }
  if (document.querySelector("#pendingForm .unsavedRow") && !confirm("Discard unsaved Pending edits and refresh?")) return;
  if (pendingDecisionBusy || pendingReviewElements().some((row) => row.saving)) return;
  try { await loadReferenceData(); await loadPendingReview(); closeNotification(); }
  catch (error) { sendNotification(error.message, {pending: true, color: "yellow"}); }
});

let pendingGoalCatalogue = [];
let pendingGoalPreviewId = 0;

function pendingDraft(row) {
  if (row.dataset.kind === "goal") {
    return {id: row.dataset.id, goalId: row.querySelector("[data-pending-field=goalId]").value || null,
      amount: row.querySelector("[data-pending-field=amount]").value};
  }
  const fields = row.dataset.kind === "transfer" ? ["date", "fromAccountId", "toAccountId", "description", "amount"] : ["date", "accountId", "description", "categoryId", "amount"];
  const draft = {id: row.dataset.id};
  for (const name of fields) {
    const value = row.querySelector(`[data-pending-field="${name}"]`).value;
    draft[name] = name.endsWith("Id") ? value || null : value;
  }
  return draft;
}

function pendingReviewElements() {
  return [...document.querySelectorAll("#pendingRows tr, #pendingTransferRows tr, #pendingGoalRows tr")];
}

function updatePendingTableSelection(table) {
  const selectAll = table.querySelector("[data-pending-select-all]");
  const selections = [...table.querySelectorAll("[data-pending-selected]")];
  const selectedCount = selections.filter((selection) => selection.checked).length;
  selectAll.disabled = selections.length === 0;
  selectAll.checked = selectedCount > 0 && selectedCount === selections.length;
  selectAll.indeterminate = selectedCount > 0 && selectedCount < selections.length;
}

async function refreshPendingSummary() {
  await Promise.all([refreshPendingSummaryGroup(false), refreshPendingSummaryGroup(true), refreshPendingGoalProjection()]);
}

async function refreshPendingSummaryGroup(selectedOnly) {
  const state = pendingSummaryState[selectedOnly ? "selected" : "all"];
  const rows = pendingReviewElements()
    .filter((row) => row.dataset.kind !== "goal" && (!selectedOnly || row.querySelector("[data-pending-selected]").checked))
    .map((row) => ({kind: row.dataset.kind, amount: row.querySelector("[data-pending-field=amount]").value}));
  const signature = JSON.stringify(rows);
  if (signature === state.signature) return;
  state.signature = signature;
  const requestId = ++state.requestId;
  const transactionTotal = document.querySelector(selectedOnly ? "#pendingSelectedTransactionTotal" : "#pendingTransactionTotal");
  const transferTotal = document.querySelector(selectedOnly ? "#pendingSelectedTransferTotal" : "#pendingTransferTotal");
  const status = document.querySelector(selectedOnly ? "#pendingSelectedSummaryStatus" : "#pendingSummaryStatus");
  if (selectedOnly && !rows.length) {
    transactionTotal.textContent = dollars(0); transferTotal.textContent = dollars(0);
    status.textContent = "";
    return;
  }
  try {
    const summary = await api("/api/pending/summary", {method: "POST", readOnly: true, body: JSON.stringify({rows})});
    if (requestId !== state.requestId) return;
    transactionTotal.textContent = summary.transactionDisplay ?? "Unavailable";
    transferTotal.textContent = summary.transferDisplay ?? "Unavailable";
    status.textContent = summary.transactionCents === null || summary.transferCents === null ? (selectedOnly ? "Correct invalid selected amounts to see selected totals." : "Correct invalid amounts to see all totals.") : "";
  } catch (error) {
    if (requestId !== state.requestId) return;
    state.signature = null;
    transactionTotal.textContent = "Unavailable"; transferTotal.textContent = "Unavailable";
    status.textContent = `Totals unavailable: ${error.message}`;
  }
}

function updatePendingRowActions(row) {
  const dirty = JSON.stringify(pendingDraft(row)) !== JSON.stringify(row.savedDraft);
  row.classList.toggle("unsavedRow", dirty);
  row.querySelector("[data-pending-save]").hidden = !dirty && !row.goalStale;
  row.querySelector("[data-pending-cancel]").hidden = !dirty;
  const defaultButton = row.querySelector("[data-pending-default-description]");
  if (defaultButton) {
    const description = pendingTransferDefaultDescription(row);
    const usingDefault = description !== null && pendingDraft(row).description === description;
    defaultButton.disabled = Boolean(row.saving || pendingDecisionBusy) || description === null || usingDefault;
    defaultButton.textContent = "Use default description";
    defaultButton.setAttribute("aria-label", `${defaultButton.textContent} for proposal ${row.dataset.id}`);
  }
}

function showPendingRowError(row, error, focus = false) {
  const status = row.querySelector("[data-pending-status]");
  status.textContent = error.message;
  status.hidden = row.dataset.kind === "goal";
  const control = error.field ? row.querySelector(`[data-pending-field="${error.field}"]`) : null;
  markInvalidField(control, status);
  if (focus) (control || row.querySelector("[data-pending-selected]"))?.focus();
}

function showPendingRefresh() {
  document.querySelector("#refreshPendingButton").hidden = false;
}

async function savePendingRow(row) {
  if (row.saving || pendingDecisionBusy) return;
  row.previewError = null;
  const controls = [...row.querySelectorAll("input, select, button")];
  try {
    row.saving = true;
    controls.forEach((control) => { control.disabled = true; });
    // Ignore an earlier blur-format response while saving this exact validated draft.
    for (const control of controls) if (control.dataset.moneyEnhanced) control.dataset.moneyRequestId = String(Number(control.dataset.moneyRequestId || "0") + 1);
    const amount = row.querySelector("[data-pending-field=amount]");
    const formatted = await api("/api/money/evaluate", {method: "POST", readOnly: true, body: JSON.stringify({expression: amount.value})}).catch((error) => {
      if (error.status === 400) error.field = "amount";
      throw error;
    });
    amount.value = formatted.inputValue;
    const draft = pendingDraft(row);
    if (row.dataset.kind === "goal") {
      const goal = pendingGoalCatalogue.find((entry) => entry.id === draft.goalId);
      const result = await api(`/api/pending/${draft.id}`, {method: "PATCH", body: JSON.stringify({
        goalId: draft.goalId, goalRevision: goal?.revision, amount: draft.amount, reviewVersion: row.reviewVersion
      })});
      row.reviewVersion = result.reviewVersion;
      row.savedDraft = draft;
      row.savedGoalRevision = goal.revision;
      row.goalStale = false;
      await refreshPendingGoalProjection();
      sendNotification("Row saved. Item remains Pending.");
      return;
    }
    await previewPendingRow(row);
    if (!row.previewValid || row.previewSignature !== JSON.stringify(draft)) {
      if (row.previewError) row.querySelector(`[data-pending-field="${row.previewError.field}"]`)?.scrollIntoView({block: "nearest"});
      return;
    }
    const {id, ...fields} = draft;
    const result = await api(`/api/pending/${id}`, {method: "PATCH", body: JSON.stringify({...fields, reviewedRole: row.reviewedRole, reviewVersion: row.reviewVersion})});
    row.reviewVersion = result.reviewVersion;
    row.savedDraft = {...draft};
    updatePendingRowActions(row);
    sendNotification("Row saved. Item remains Pending.");
  } catch (error) {
    row.previewError = error;
    showPendingRowError(row, error);
    if (error.code === "pendingStale") showPendingRefresh();
    if (row.dataset.kind === "goal") {
      showFormError(document.querySelector("#pendingForm"), error, false);
      refreshPendingGoalProjection();
    }
  } finally {
    row.saving = false;
    controls.forEach((control) => { control.disabled = false; });
    if (row.previewError?.field) row.querySelector(`[data-pending-field="${row.previewError.field}"]`)?.focus();
    updatePendingRowActions(row);
  }
}

function pendingTransferDefaultDescription(row) {
  const destination = accounts.find((account) => String(account.id) === String(row.querySelector("[data-pending-field=toAccountId]").value));
  return destination?.defaultTransferDescription ?? null;
}

function usePendingTransferDescription(row) {
  if (row.dataset.kind !== "transfer" || row.saving || pendingDecisionBusy) return false;
  const description = pendingTransferDefaultDescription(row);
  if (description === null) return false;
  row.querySelector("[data-pending-field=description]").value = description;
  updatePendingRowActions(row); previewPendingRow(row);
  return true;
}

function cancelPendingRowChanges(row) {
  if (row.saving) return;
  for (const control of row.querySelectorAll("[data-pending-field]")) control.value = row.savedDraft[control.dataset.pendingField];
  if (row.dataset.kind === "goal") {
    setPendingGoalOptions(row.querySelector("[data-pending-field=goalId]"), row.savedDraft.goalId);
    showPendingGoalCurrent(row, pendingGoalCatalogue.find((goal) => goal.id === row.savedDraft.goalId));
  }
  updatePendingRowActions(row);
  previewPendingRow(row);
}

async function previewPendingRow(row, refreshSummary = true) {
  if (refreshSummary) refreshPendingSummary();
  if (row.dataset.kind === "goal") return;
  const requestId = (row.previewRequestId || 0) + 1;
  row.previewRequestId = requestId;
  row.reviewedRole = null; row.previewValid = false; row.previewSignature = null;
  row.previewChecking = true; row.previewError = null;
  const status = row.querySelector("[data-pending-status]");
  status.textContent = ""; status.hidden = true;
  for (const control of row.querySelectorAll("[data-server-invalid]")) clearInvalidField(control);
  const draft = pendingDraft(row);
  try {
    const preview = await api("/api/pending/preview", {method: "POST", readOnly: true, body: JSON.stringify({...draft, kind: row.dataset.kind})});
    if (row.previewRequestId !== requestId || JSON.stringify(pendingDraft(row)) !== JSON.stringify(draft)) return;
    row.previewValid = true; row.reviewedRole = preview.reviewedRole; row.previewSignature = JSON.stringify(draft);
    if (row.dataset.kind !== "transfer" && row.dataset.originalRole !== preview.reviewedRole) {
      status.textContent = `Reporting Role changed from ${row.dataset.originalRole} to ${preview.reviewedRole}. Current ledger effect: ${dollars(preview.ledgerAmountCents, true)}. Check this sign before approval.`;
      status.hidden = false;
    }
  } catch (error) {
    if (row.previewRequestId === requestId) {
      row.previewError = error;
      showPendingRowError(row, error);
    }
  } finally {
    if (row.previewRequestId === requestId) row.previewChecking = false;
  }
}

function setPendingGoalOptions(control, selectedId) {
  control.replaceChildren();
  const accounts = new Map();
  for (const goal of pendingGoalCatalogue) {
    if (!accounts.has(goal.accountId)) {
      const group = document.createElement("optgroup");
      group.label = goal.accountName;
      control.append(group);
      accounts.set(goal.accountId, group);
    }
    option(accounts.get(goal.accountId), goal.id, goal.name);
  }
  if (!pendingGoalCatalogue.some((goal) => String(goal.id) === String(selectedId))) {
    option(control, selectedId ?? "", "Unavailable");
  }
  control.value = selectedId ?? "";
}

function showPendingGoalCurrent(row, goal) {
  const cell = row.cells[3];
  cell.replaceChildren();
  if (!goal) { cell.textContent = "Unavailable"; return; }
  const saved = actionButton(dollars(goal.savedCents), () => row.querySelector("[data-pending-field=amount]").focus(), "pendingGoalSaved");
  cell.append(saved, ` of ${savingsGoalMoney(goal.targetCents)}`);
  const progress = savingsGoalProgressElement(goal);
  if (progress) cell.append(progress);
}

function renderPendingGoalFields(row, proposal) {
  const select = document.createElement("select");
  select.dataset.pendingField = "goalId";
  select.setAttribute("aria-label", `Savings Fund for proposal ${proposal.id}`);
  setPendingGoalOptions(select, proposal.goalId);
  row.insertCell().append(select);
  row.insertCell();
  const amount = document.createElement("input");
  amount.type = "text"; amount.inputMode = "decimal"; amount.dataset.money = "true";
  amount.dataset.pendingField = "amount"; amount.value = proposal.amount;
  amount.setAttribute("aria-label", `Proposed amount for proposal ${proposal.id}`);
  row.insertCell().append(amount);
  row.insertCell().className = "pendingGoalUnassigned";
  row.savedGoalRevision = proposal.goalRevision;
  showPendingGoalCurrent(row, pendingGoalCatalogue.find((goal) => goal.id === proposal.goalId));
  select.addEventListener("change", () => {
    showPendingGoalCurrent(row, pendingGoalCatalogue.find((goal) => String(goal.id) === String(select.value)));
    updatePendingRowActions(row);
    refreshPendingGoalProjection();
  });
  const amountChanged = () => {
    updatePendingRowActions(row);
    refreshPendingGoalProjection();
  };
  amount.addEventListener("input", amountChanged);
  amount.addEventListener("change", amountChanged);
  amount.addEventListener("keydown", (event) => {
    if (!event.defaultPrevented && !event.isComposing && event.key === "Enter" && !row.querySelector("[data-pending-save]").hidden) {
      event.preventDefault();
      if (!event.repeat) savePendingRow(row);
    }
  });
}

async function refreshPendingGoalProjection() {
  const requestId = ++pendingGoalPreviewId;
  const goalRows = [...document.querySelectorAll("#pendingGoalRows tr")];
  if (!goalRows.length) return;
  const rows = pendingReviewElements().map((row) => ({...pendingDraft(row),
    kind: row.dataset.kind, selected: row.querySelector("[data-pending-selected]").checked}));
  try {
    const projection = await api("/api/pending/goals-preview", {method: "POST", readOnly: true, body: JSON.stringify({rows})});
    if (requestId !== pendingGoalPreviewId || !goalRows[0]?.isConnected) return;
    const goals = projection.savingsGoals.goals;
    const catalogueChanged = JSON.stringify(goals) !== JSON.stringify(pendingGoalCatalogue);
    pendingGoalCatalogue = goals;
    for (const row of goalRows) {
      const select = row.querySelector("[data-pending-field=goalId]");
      const goal = goals.find((entry) => String(entry.id) === String(select.value));
      const savedGoal = goals.find((entry) => entry.id === row.savedDraft.goalId);
      row.goalStale = savedGoal?.revision !== row.savedGoalRevision;
      if (catalogueChanged) setPendingGoalOptions(select, select.value);
      const amount = row.querySelector("[data-pending-field=amount]");
      const invalid = Boolean(projection.invalid[row.dataset.id]);
      amount.setAttribute("aria-invalid", String(invalid));
      const unassigned = goal ? projection.unassigned[goal.accountId] : null;
      row.cells[5].textContent = unassigned == null ? "Unavailable" : dollars(unassigned);
      row.cells[5].classList.toggle("negativeAmount", unassigned < 0);
      row.classList.toggle("pendingGoalOverallocated", unassigned < 0);
      if (catalogueChanged || !row.cells[3].hasChildNodes()) showPendingGoalCurrent(row, goal);
      updatePendingRowActions(row);
    }
  } catch {
    if (requestId !== pendingGoalPreviewId) return;
    for (const row of goalRows) {
      row.cells[5].textContent = "Unavailable";
      row.cells[5].classList.remove("negativeAmount");
      row.classList.remove("pendingGoalOverallocated");
    }
  }
}

function appendPendingActions(row, proposal) {
  const actions = row.insertCell();
  const save = actionButton("Save Row", () => savePendingRow(row));
  save.dataset.pendingSave = "true";
  const cancel = actionButton("Cancel Changes", () => cancelPendingRowChanges(row));
  cancel.dataset.pendingCancel = "true";
  save.hidden = cancel.hidden = true;
  const saveActions = document.createElement("span"); saveActions.className = "pendingSaveActions";
  saveActions.append(save, cancel); actions.append(saveActions, " ");
  if (proposal.kind === "transfer") {
    const defaultDescription = actionButton("Use default description", () => usePendingTransferDescription(row));
    defaultDescription.dataset.pendingDefaultDescription = "true";
    defaultDescription.setAttribute("aria-label", `Use default description for proposal ${proposal.id}`);
    actions.append(defaultDescription, " ");
  }
}

async function loadPendingReview() {
  ++pendingGoalPreviewId;
  for (const state of Object.values(pendingSummaryState)) { ++state.requestId; state.signature = null; }
  document.querySelector("#pendingSelectedTransactionTotal").textContent = dollars(0);
  document.querySelector("#pendingSelectedTransferTotal").textContent = dollars(0);
  document.querySelector("#pendingSelectedSummaryStatus").textContent = "";
  document.querySelector("#pendingSummaryStatus").textContent = "";
  const review = await api("/api/pending");
  document.querySelector("#refreshPendingButton").hidden = true;
  const transactionBody = document.querySelector("#pendingRows"), transferBody = document.querySelector("#pendingTransferRows");
  const goalBody = document.querySelector("#pendingGoalRows");
  transactionBody.replaceChildren(); transferBody.replaceChildren(); goalBody.replaceChildren();
  pendingGoalCatalogue = review.savingsGoals?.goals ?? [];
  document.querySelector("#pendingGoalsHeading").textContent = `Savings Goals (${review.goalCount ?? 0})`;
  document.querySelector("#pendingTransactionsHeading").textContent = `Transactions (${review.transactionCount})`;
  document.querySelector("#pendingTransfersHeading").textContent = `Transfers (${review.transferCount})`;
  document.querySelector("#pendingEmpty").hidden = Boolean(review.count);
  document.querySelector("#approvePendingButton").hidden = !review.count;
  document.querySelector("#approveAllPendingButton").hidden = !review.count;
  document.querySelector("#rejectPendingButton").hidden = !review.count;
  const previews = [];
  for (const proposal of review.rows) {
    const body = proposal.kind === "goal" ? goalBody : proposal.kind === "transfer" ? transferBody : transactionBody;
    const row = body.insertRow(); row.dataset.kind = proposal.kind; row.dataset.id = proposal.id; row.dataset.originalRole = proposal.originalRole; row.reviewVersion = proposal.reviewVersion;
    const selected = document.createElement("input"); selected.type = "checkbox"; selected.setAttribute("aria-label", `Select proposal ${proposal.id} from ${proposal.label}`); selected.dataset.pendingSelected = "true"; row.insertCell().append(selected);
    row.insertCell().textContent = proposal.label;
    if (proposal.kind === "goal") renderPendingGoalFields(row, proposal);
    else for (const [name, label] of (proposal.kind === "transfer" ? [["date", "Date"], ["fromAccountId", "From Account"], ["toAccountId", "To Account"], ["description", "Description"], ["amount", "Positive Amount"]] : [["date", "Date"], ["accountId", "Account"], ["description", "Description"], ["categoryId", "Category"], ["amount", "Entered Amount"]])) {
      const control = document.createElement(["accountId", "categoryId", "fromAccountId", "toAccountId"].includes(name) ? "select" : "input");
      control.dataset.pendingField = name; control.setAttribute("aria-label", `${label} for proposal ${proposal.id}`);
      if (["fromAccountId", "toAccountId"].includes(name)) setAccountOptions(control, transferAccountsWith(proposal[name]), "Select account", proposal[name]);
      else if (name === "accountId") setAccountOptions(control, activeAccountsWith(proposal.accountId), "Select account", proposal.accountId);
      else if (name === "categoryId") setMixedCategoryOptions(control, categories.filter((category) => category.active && !category.hasChildren || category.id === proposal.categoryId), "Select category", proposal.categoryId);
      else { control.type = name === "date" ? "date" : "text"; control.value = proposal[name]; if (name === "amount") { control.inputMode = "decimal"; control.dataset.money = "true"; } }
      if (control.tagName === "SELECT" && proposal[name] && control.value !== String(proposal[name])) { option(control, proposal[name], `Unavailable ${label} (ID ${proposal[name]})`); control.value = proposal[name]; }
      row.insertCell().append(control);
      if (name === "description") attachDescriptionTypeAhead(control);
      const changed = (event) => {
        if (row.dataset.kind === "transfer" && name === "toAccountId" && event.type === "change" && usePendingTransferDescription(row)) return;
        updatePendingRowActions(row); previewPendingRow(row);
      };
      control.addEventListener("input", changed);
      control.addEventListener("change", changed);
      control.addEventListener("keydown", (event) => {
        if (!event.defaultPrevented && !event.isComposing && event.key === "Enter" && control.tagName === "INPUT" && row.classList.contains("unsavedRow")) {
          event.preventDefault(); if (!event.repeat) savePendingRow(row);
        }
      });
    }
    const status = document.createElement("div"); status.id = `pending-error-${proposal.id}`; status.dataset.pendingStatus = "true"; status.className = "formHint"; status.setAttribute("role", "status"); status.hidden = true; row.cells[proposal.kind === "goal" ? 4 : row.cells.length - 1].append(status);
    row.savedDraft = pendingDraft(row);
    row.goalStale = Boolean(proposal.goalStale);
    appendPendingActions(row, proposal);
    updatePendingRowActions(row);
    previews.push(previewPendingRow(row, false));
  }
  updatePendingTableSelection(transactionBody.parentElement);
  updatePendingTableSelection(transferBody.parentElement);
  updatePendingTableSelection(goalBody.parentElement);
  enhanceMoneyInputs(transactionBody); enhanceMoneyInputs(transferBody); enhanceMoneyInputs(goalBody);
  await Promise.all(previews);
  await refreshPendingSummary();
}

async function decidePendingSelection(decision, approveAll = false) {
  if (pendingDecisionBusy) return;
  const form = document.querySelector("#pendingForm");
  showFormError(form, {message: ""});
  const allRows = pendingReviewElements();
  const selected = approveAll ? allRows : allRows.filter((row) => row.querySelector("[data-pending-selected]").checked);
  if (!selected.length) { showFormError(form, {message: "Select at least one item."}); return; }
  if (allRows.some((row) => row.saving)) { showFormError(form, {message: "Wait for the row save to finish."}); return; }
  const rows = [];
  for (const row of selected) {
    const draft = pendingDraft(row);
    const goalRow = row.dataset.kind === "goal";
    if (decision === "approve" && goalRow && row.goalStale) {
      showFormError(form, {message: "Save Row to confirm the current Savings Goal before approval."});
      row.querySelector("[data-pending-save]").focus();
      return;
    }
    if (approveAll && JSON.stringify(draft) !== JSON.stringify(row.savedDraft)) {
      showPendingRowError(row, {message: "Save or cancel this row’s edits."}, true);
      showFormError(form, {message: "Save or cancel the marked row’s edits."});
      return;
    }
    if (decision === "approve" && !goalRow && (!row.previewValid || row.previewSignature !== JSON.stringify(draft))) {
      if (row.previewChecking) {
        showFormError(form, {message: "Checking selected items. Try again shortly."});
      } else {
        const error = row.previewError || {message: "Check this row again."};
        const checkUnavailable = error.code === "connection" || error.status >= 500;
        showFormError(form, {message: checkUnavailable ? "Couldn’t check the selected item." : "Check the marked row."});
        showPendingRowError(row, error, true);
        if (!row.previewError || checkUnavailable) previewPendingRow(row);
      }
      return;
    }
    const goal = goalRow ? pendingGoalCatalogue.find((entry) => entry.id === draft.goalId) : null;
    const reviewFields = goalRow ? {goalRevision: goal?.revision} : {reviewedRole: row.reviewedRole};
    rows.push(decision === "approve" ? {...draft, ...reviewFields, reviewVersion: row.reviewVersion} : {id: draft.id, reviewVersion: row.reviewVersion});
  }
  const transactionCount = selected.filter((row) => row.dataset.kind === "transaction").length;
  const transferCount = selected.filter((row) => row.dataset.kind === "transfer").length;
  const goalCount = selected.length - transactionCount - transferCount;
  const totals = goalCount ? `${transactionCount} transactions, ${transferCount} transfers, and ${goalCount} Savings Goal proposals` : `${transactionCount} transactions and ${transferCount} transfers`;
  if (approveAll && !window.confirm(`Approve all ${rows.length} pending items — ${totals}? This will apply them to your ledger.`)) return;
  if (decision === "reject" && (transferCount || goalCount) && !window.confirm(`Reject ${rows.length} selected pending item${rows.length === 1 ? "" : "s"} - ${totals}? This cannot be undone.`)) return;
  pendingDecisionBusy = true;
  try {
    let result;
    try { result = await api("/api/pending/decision", {method: "POST", body: JSON.stringify({decision, rows, approveAll})}); }
    catch (error) {
      showFormError(form, error);
      const row = selected.find((item) => item.dataset.id === String(error.rowId));
      if (row) showPendingRowError(row, error, true);
      if (error.code === "pendingStale" || error.unconfirmed) showPendingRefresh();
      if (error.code === "pendingRoleChanged" && row) await previewPendingRow(row);
      if (error.code === "pendingGoalStale") await refreshPendingGoalProjection();
      return;
    }
    const action = decision === "approve" ? "Approved" : "Rejected";
    const confirmed = `${action} ${result.count} item${result.count === 1 ? "" : "s"}.`;
    const drafts = allRows.filter((row) => !selected.includes(row) && row.classList.contains("unsavedRow")).map((row) => ({id: row.dataset.id, draft: pendingDraft(row)}));
    selected.forEach((row) => row.remove());
    form.querySelectorAll(".pendingTable").forEach(updatePendingTableSelection);
    try {
      await loadPendingReview();
      for (const saved of drafts) {
        const row = pendingReviewElements().find((item) => item.dataset.id === saved.id);
        if (!row) continue;
        for (const control of row.querySelectorAll("[data-pending-field]")) control.value = saved.draft[control.dataset.pendingField];
        updatePendingRowActions(row);
        if (row.dataset.kind === "goal") showPendingGoalCurrent(row, pendingGoalCatalogue.find((goal) => goal.id === saved.draft.goalId));
        await previewPendingRow(row);
      }
    } catch {
      showPendingRefresh();
      showFormError(form, {message: `${confirmed} Pending couldn’t refresh.`});
      sendNotification(confirmed);
      return;
    }
    if (decision === "approve" && result.count === 1 && rows.length === 1 && !goalCount) {
      const approved = rows[0];
      const transfer = selected[0].dataset.kind === "transfer";
      await ledgerNotification(transfer ? "Approved - Transfer added" : "Approved - Transaction added", transfer ? [approved.fromAccountId, approved.toAccountId] : [approved.accountId]);
    } else sendNotification(confirmed);
  } finally {
    pendingDecisionBusy = false;
    pendingReviewElements().forEach(updatePendingRowActions);
  }
}

document.querySelector("#refreshPendingButton").addEventListener("click", async (event) => {
  if (pendingDecisionBusy || pendingReviewElements().some((row) => row.saving)) return;
  const form = document.querySelector("#pendingForm");
  if (form.querySelector(".unsavedRow") && !window.confirm("Refresh Pending and discard unsaved edits?")) return;
  const button = event.currentTarget;
  button.disabled = true;
  try { await loadReferenceData(); await loadPendingReview(); showFormError(form, {message: ""}); }
  catch { showFormError(form, {message: "Couldn’t refresh Pending."}); showPendingRefresh(); }
  finally { button.disabled = false; }
});

document.querySelector("#reviewPendingButton").addEventListener("click", () => window.location.assign(ledgerUrl("/pending")));
document.querySelector("#logOutButton").addEventListener("click", async () => { await api("/api/logout", {method: "POST"}); try { await OfflineFinance.clear(browserSession?.userId); } catch {} location.assign("/sign-in"); });
document.querySelector("#integrationTransferSettingsForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    await api("/api/settings/integration-transfers", {method: "PUT", body: JSON.stringify({useDefaultDescription: document.querySelector("#integrationTransferDefaultDescription").checked})});
    form.querySelector(".formError").textContent = "";
    sendNotification("Integration settings saved.");
  } catch (error) { showFormError(form, error); }
});

document.querySelector("#integrationSecretForm").addEventListener("submit", async (event) => {
  event.preventDefault(); const form = event.currentTarget;
  try { await api("/api/integration-secrets", {method: "POST", body: JSON.stringify({label: document.querySelector("#integrationSecretLabel").value})}); form.reset(); form.querySelector(".formError").textContent = ""; await loadIntegrationSecrets(); }
  catch (error) { showFormError(form, error); }
});
for (const table of document.querySelectorAll("#pendingForm .pendingTable")) {
  table.addEventListener("change", (event) => {
    const selection = event.target;
    if (selection.matches("[data-pending-select-all]")) {
      for (const rowSelection of table.querySelectorAll("[data-pending-selected]")) rowSelection.checked = selection.checked;
    } else if (!selection.matches("[data-pending-selected]")) return;
    updatePendingTableSelection(table);
    refreshPendingSummary();
  });
}
document.querySelector("#pendingForm").addEventListener("submit", (event) => { event.preventDefault(); decidePendingSelection("approve"); });
document.querySelector("#approveAllPendingButton").addEventListener("click", () => decidePendingSelection("approve", true));
document.querySelector("#rejectPendingButton").addEventListener("click", () => decidePendingSelection("reject"));
function entryRequestId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
}

function configurePendingEntry(kind, editing, ledgerPath = null) {
  const form = document.querySelector(`#${kind.toLowerCase()}Form`);
  form.postingGoalRequest = null;
  form.postingGoals = [];
  form.postingGoalsLoading = false;
  form.querySelector('[type="submit"]').disabled = false;
  for (const select of form.querySelectorAll("select[id$='Goal']")) {
    select.goalChoiceExplicit = false;
    select.closest("label").hidden = true;
  }
  form.pendingRequestId = entryRequestId(); form.pendingBusy = false;
  form.pendingSubmissionBody = null;
  form.movePath = ledgerPath;
  form.moveSnapshot = ledgerPath ? api(`${ledgerPath}/pending-snapshot`).then((result) => {
    const original = JSON.parse(form.dataset.originalValues), first = result.snapshot[0];
    const matches = original.date === first.date && original.description === first.description && (kind === "Transfer" ? String(original.fromAccountId || '') === String(first.accountId || '') && String(original.toAccountId || '') === String(result.snapshot[1].accountId || '') && original.amount === first.enteredAmount : String(original.accountId || '') === String(first.accountId || '') && String(original.categoryId || '') === String(first.categoryId || '') && original.pinned === Boolean(first.pinned) && original.amount === first.enteredAmount);
    return matches ? {snapshot: result.snapshot} : {error: new Error("This entry changed. Reopen it before moving to Pending.")};
  }).catch((error) => ({error})) : null;
  document.querySelector(`#save${kind}PendingButton`).hidden = editing;
  document.querySelector(`#move${kind}PendingButton`).hidden = !editing || !ledgerPath;
  updatePendingEntryAvailability();
}

function updatePendingEntryAvailability() {
  const button = document.querySelector("#saveTransactionPendingButton");
  const paired = document.querySelector("#alsoLogReimbursement").checked;
  const transactionForm = button.form;
  const transferButton = document.querySelector("#saveTransferPendingButton");
  button.disabled = transactionForm.postingGoalsLoading ||
    Boolean(entryGoalChoice("transactionGoal", transactionForm) || (paired && entryGoalChoice("reimbursementGoal", transactionForm)));
  transferButton.disabled = transferButton.form.postingGoalsLoading ||
    Boolean(entryGoalChoice("transferFromGoal", transferButton.form) || entryGoalChoice("transferToGoal", transferButton.form));
}

function pendingEntryFields(kind) {
  const fields = entryFields(kind);
  if (kind === "Transfer") {
    const {date, fromAccountId, toAccountId, description, amount} = fields;
    return {type: "transfer", date, fromAccountId: fromAccountId || null, toAccountId: toAccountId || null, description, amount};
  }
  return {...fields, accountId: fields.accountId || null, categoryId: fields.categoryId || null};
}

async function saveEntryPending(kind) {
  const form = document.querySelector(`#${kind.toLowerCase()}Form`);
  if (document.querySelector(`#save${kind}PendingButton`).disabled) return;
  if (form.pendingBusy || !form.reportValidity()) return;
  const payload = {submissionId: form.pendingRequestId, ...pendingEntryFields(kind)};
  if (kind === "Transaction" && document.querySelector("#alsoLogReimbursement").checked) {
    payload.reimbursement = entryReimbursementPayload();
  }
  const body = JSON.stringify(payload);
  const retrying = Boolean(form.pendingSubmissionBody);
  if (retrying && form.pendingSubmissionBody !== body) {
    showFormError(form, {message: "Check Pending before saving a changed draft."});
    return;
  }
  showFormError(form, {message: ""});
  form.pendingSubmissionBody ||= body;
  form.pendingBusy = true;
  try { await api("/api/pending/manual", {method: "POST", body: form.pendingSubmissionBody}); }
  catch (error) {
    if (error.unconfirmed) {
      showFormError(form, {message: "Save unconfirmed. Retry Save as Pending."});
    } else {
      if (error.code !== "pendingAlreadySubmitted" && (!retrying || error.status === 400 || error.status === 413)) form.pendingSubmissionBody = null;
      showFormError(form, error);
    }
    return;
  } finally { form.pendingBusy = false; }
  form.pendingSubmissionBody = null;
  document.querySelector(`#${kind.toLowerCase()}Dialog`).close();
  simulatorRecordingRowId = null;
  sendNotification("Saved to Pending.");
  await refreshAfterSave(async () => { await refreshDailyPage(); await refreshPendingCount(); }, "Saved to Pending. Couldn’t refresh.");
}

async function moveEntryPending(kind) {
  const form = document.querySelector(`#${kind.toLowerCase()}Form`);
  if (form.pendingBusy || !form.movePath) return;
  showFormError(form, {message: ""});
  form.pendingBusy = true;
  try {
    const payload = pendingEntryFields(kind), {type, ...ordinaryFields} = payload;
    const comparison = kind === "Transfer" ? {...ordinaryFields, fromAccountId: String(payload.fromAccountId), toAccountId: String(payload.toAccountId), amount: submittedMoneyValue(payload.amount)} : {...payload, accountId: String(payload.accountId), categoryId: String(payload.categoryId || ""), amount: submittedMoneyValue(payload.amount), alsoLogReimbursement: false};
    // Compare fields by value; object property order is not draft state.
    const original = JSON.parse(form.dataset.originalValues);
    if (Object.keys(original).some((key) => original[key] !== comparison[key])) throw new Error("Save or cancel your edits first.");
    const {snapshot, error} = await form.moveSnapshot;
    if (error) {
      if (error.code === "connection" || error.status >= 500) throw new Error("Can’t check this entry. Reopen it to retry.");
      throw error;
    }
    if (!window.confirm("Move this event to Pending? It will be removed from balances and reports immediately until approval. Linked Simulator rows will return to Planned and affect projections again, retaining their saved values. Later approval will not relink them. Rejection leaves the event outside the ledger.")) return;
    await api(`${form.movePath}/move-to-pending`, {method: "POST", body: JSON.stringify({requestId: form.pendingRequestId, snapshot})});
    document.querySelector(`#${kind.toLowerCase()}Dialog`).close();
    sendNotification("Moved to Pending.");
    await refreshAfterSave(async () => { await refreshDailyPage(); await refreshPendingCount(); }, "Moved to Pending. Couldn’t refresh.");
  } catch (error) { showFormError(form, error); }
  finally { form.pendingBusy = false; }
}

for (const kind of ["Transaction", "Transfer"]) {
  document.querySelector(`#save${kind}PendingButton`).addEventListener("click", () => saveEntryPending(kind));
  document.querySelector(`#move${kind}PendingButton`).addEventListener("click", () => moveEntryPending(kind));
}
document.querySelector("#accountActive").addEventListener("change", () => {
  const active = document.querySelector("#accountActive").checked, pin = document.querySelector("#accountPinnedForSelection");
  pin.disabled = !active; if (!active) pin.checked = false;
});

function highlightSettingsTemplate() {
  const value = new URLSearchParams(location.search).get("highlightTemplate");
  if (!value || location.hash !== "#templates") return;
  const target = [...completeBudgetTemplates("expense"), ...completeBudgetTemplates("income")].find((template) => String(template.id) === value);
  const row = target && document.querySelector(`#templateRows tr[data-template-id="${target.id}"]`);
  if (!row) return;
  row.scrollIntoView({block: "center"}); row.classList.add("templateHighlight");
  window.setTimeout(() => row.classList.remove("templateHighlight"), 4000);
}

for (const select of document.querySelectorAll("[data-budget-template-select]")) {
  select.addEventListener("change", () => {
    showFormError(select.form, {message: ""});
    refreshBudgetTemplateDetails(select.form);
  });
}

document.querySelector("#auditPerPage").addEventListener("change", () => navigateAuditPage(1));
document.querySelector("#auditPrevious").addEventListener("click", () => navigateAuditPage(auditCurrentPage - 1));
document.querySelector("#auditNext").addEventListener("click", () => navigateAuditPage(auditCurrentPage + 1));

async function loadLedgerName() {
  const ledger = await api("/api/ledger");
  document.querySelector("#ledgerName").value = ledger.name;
  document.querySelector("#ledgerName").disabled = browserSession?.role !== "owner";
  document.querySelector("#saveLedgerNameButton").hidden = browserSession?.role !== "owner";
}
document.querySelector("#ledgerNameForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  document.querySelector("#ledgerNameStatus").textContent = "";
  showFormError(event.currentTarget, {message: ""});
  try {
    const ledger = await api("/api/ledger", {method: "PUT", body: JSON.stringify({name: document.querySelector("#ledgerName").value})});
    document.querySelector("#ledgerName").value = ledger.name;
    document.querySelector("#ledgerNameStatus").textContent = "Ledger name saved";
    const refreshed = await api("/api/session"); browserSession.ledgers = refreshed.ledgers;
    const selector = document.querySelector("#ledgerSelect"); selector.replaceChildren();
    for (const item of refreshed.ledgers) option(selector, item.id, item.id === browserSession.ledgerId ? `Ledger: ${item.label}` : item.label);
    selector.value = browserSession.ledgerId;
    ledgerFormFingerprints.set(document.querySelector("#ledgerNameForm"), formFingerprint(document.querySelector("#ledgerNameForm")));
  } catch (error) { showFormError(document.querySelector("#ledgerNameForm"), error); }
});

function renderLedgerPreferences(sharing) {
  const form = document.querySelector("#ledgerPreferencesForm");
  if (!form || !sharing.ledgerPreferences) return;
  const preferences = sharing.ledgerPreferences;
  const owner = browserSession.role === "owner";
  const months = Array.from({length: 12}, (_, index) => [
    index + 1, new Date(Date.UTC(2000, index, 1)).toLocaleDateString(preferences.locale, {month: "long", timeZone: "UTC"})
  ]);
  const fields = [
    ["displayCurrency", Object.entries(sharing.currencyOptions).map(([code, label]) => [code, `${code} — ${label}`]), preferences.displayCurrency],
    ["fiscalYearStartMonth", months, preferences.fiscalYearStartMonth],
    ["ledgerLocale", Object.entries(sharing.localeOptions), preferences.locale],
  ];
  for (const [id, options, value] of fields) {
    const select = document.getElementById(id);
    select.replaceChildren();
    for (const [key, label] of options) option(select, key, label);
    select.value = String(value);
    select.disabled = !owner;
  }
  document.getElementById("saveLedgerPreferencesButton").hidden = !owner;
  form.hidden = false;
}

document.querySelector("#ledgerPreferencesForm")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  if (form.writeBusy) return;
  const status = document.getElementById("ledgerPreferencesStatus");
  status.textContent = "";
  showFormError(form, {message: ""});
  const button = document.getElementById("saveLedgerPreferencesButton");
  button.disabled = form.writeBusy = true;
  const selectedLedger = browserSession.ledgerId;
  try {
    const preferences = await api("/api/ledger/preferences", {
      method: "PUT", headers: {"X-Ledger-ID": selectedLedger},
      body: JSON.stringify({
        displayCurrency: document.getElementById("displayCurrency").value,
        fiscalYearStartMonth: Number(document.getElementById("fiscalYearStartMonth").value),
        locale: document.getElementById("ledgerLocale").value,
      }),
    });
    if (browserSession.ledgerId !== selectedLedger) return;
    browserSession.ledgerPreferences = preferences;
    for (const prefix of document.querySelectorAll(".moneyInputPrefix")) prefix.textContent = preferences.currencySymbol.trim();
    status.textContent = "Ledger preferences saved.";
    ledgerFormFingerprints.set(form, formFingerprint(form));
    renderAccounts();
    renderTemplates();
    await refreshAfterSave(async () => renderLedgerPreferences(await api("/api/sharing")), "Preferences saved. Couldn’t refresh Ledger & Sharing.");
  } catch (error) {
    showFormError(form, error);
  } finally {
    button.disabled = form.writeBusy = false;
  }
});

function ledgerUrl(path, ledgerId = browserSession?.ledgerId) {
  const target = new URL(path, location.href);
  if (ledgerId) target.searchParams.set("ledger", ledgerId);
  return `${target.pathname}${target.search}${target.hash}`;
}

const ledgerFormFingerprints = new Map();
function formFingerprint(form) {
  return JSON.stringify([...form.querySelectorAll("input, select")].map((control) => control.type === "checkbox" ? control.checked : control.value));
}
function rememberLedgerForms() {
  for (const id of ["ledgerNameForm", "ledgerPreferencesForm", "budgetSettingsForm", "integrationTransferSettingsForm", "sharingInviteForm"]) {
    const form = document.querySelector(`#${id}`);
    if (form) ledgerFormFingerprints.set(form, formFingerprint(form));
  }
}
function hasLedgerDrafts(excludeCreateDialog = false) {
  const openDialog = [...document.querySelectorAll("dialog[open]")].some((dialog) => !excludeCreateDialog || dialog.id !== "createLedgerDialog");
  return openDialog || activeSimulatorDirtyRows().length > 0 || document.querySelector(".unsavedRow") !== null || [...ledgerFormFingerprints].some(([form, saved]) => formFingerprint(form) !== saved);
}

async function initializeLedgerNavigation() {
  const selector = document.querySelector("#ledgerSelect");
  if (new URL(location.href).searchParams.get("notice") === "ledger-permissions") document.querySelector("#ledgerSwitchError").textContent = "Switched ledgers. Your role cannot access the previous section, so Dashboard is open.";
  selector.replaceChildren();
  if (!browserSession.ledgerId) option(selector, "", "Select ledger");
  for (const ledger of browserSession.ledgers) option(selector, ledger.id, ledger.id === browserSession.ledgerId ? `Ledger: ${ledger.label}` : ledger.label);
  selector.value = browserSession.ledgerId || "";
  document.querySelector("#ledgerSelectLabel").hidden = browserSession.ledgers.length === 0;
  if (browserSession.ledgerId) history.replaceState({}, "", ledgerUrl(location.href));
  selector.addEventListener("change", async () => {
    const destinationId = selector.value;
    selector.value = browserSession.ledgerId || "";
    if (!destinationId || destinationId === browserSession.ledgerId) return;
    if (hasLedgerDrafts() && !confirm("Discard unsaved changes and switch ledgers?")) return;
    try {
      const destination = await api("/api/session", {headers: {"X-Ledger-ID": destinationId}});
      if (destination.ledgerId !== destinationId) throw new Error("No access to the selected ledger");
      const target = new URL(location.href);
      target.search = ""; // Record filters and selected planning rows belong to the source ledger.
      target.searchParams.set("ledger", destinationId);
      if (destination.role === "auditor" && (currentPath === "/pending" || (currentPath === "/settings" && target.hash === "#integrations"))) {
        target.pathname = "/"; target.hash = ""; target.searchParams.set("notice", "ledger-permissions");
      }
        simulatorDirtyRows.clear();
      location.assign(target);
    } catch (error) { document.querySelector("#ledgerSwitchError").textContent = error.message; }
  });
  // Keep ordinary links and download links tied to this tab's authorized context.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a");
    if (!link || !browserSession.ledgerId) return;
    const target = new URL(link.href, location.href);
    if (target.protocol !== "blob:" && target.origin === location.origin && !["/sign-in", "/docs", "/openapi.json"].includes(target.pathname) && !link.getAttribute("href").startsWith("#")) link.href = ledgerUrl(target);
  }, true);
  preserveLedgerLinks();
  window.addEventListener("popstate", (event) => {
    if (new URL(location.href).searchParams.get("ledger") !== browserSession.ledgerId) { event.stopImmediatePropagation(); location.reload(); }
  }, true);
}

function sharingAction(cell, label, action) {
  const button = actionButton(label, action);
  button.dataset.viewControl = "true";
  cell.append(button);
  return button;
}

async function loadSharing() {
  const sharing = await api("/api/sharing");
  renderLedgerPreferences(sharing);
  const body = document.querySelector("#sharingMemberRows"); body.replaceChildren();
  const isOwner = browserSession.role === "owner";
  document.querySelector("#sharingInviteEntry").hidden = !isOwner;
  document.querySelector("#sentInvitations").hidden = !isOwner;
  renderOutgoingOwnershipTransfer(sharing);
  for (const member of sharing.members) {
    const row = body.insertRow();
    row.insertCell().textContent = member.username + (!member.enabled ? " (access revoked)" : !member.loginEnabled ? " (login disabled)" : "");
    const roleCell = row.insertCell(); const actions = row.insertCell();
    if (member.role === "owner") row.className = "ownerAccessRow";
    if (isOwner && member.role !== "owner") {
      const role = document.createElement("select"); role.setAttribute("aria-label", `Role for ${member.username}`);
      option(role, "member", "Member"); option(role, "auditor", "Auditor"); role.value = member.role; roleCell.append(role);
      sharingAction(actions, "Save role", async () => {
        try { await api(`/api/sharing/${member.id}`, {method: "PATCH", body: JSON.stringify({role: role.value})}); await loadSharing(); sendNotification("Role saved."); }
        catch (error) { document.querySelector("#sharingStatus").textContent = error.message; }
      });
      if (member.enabled) sharingAction(actions, "Revoke access", async () => {
        if (!confirm(`Revoke ${member.username}'s access to this ledger?`)) return;
        try { await api(`/api/sharing/${member.id}`, {method: "PATCH", body: JSON.stringify({revoke: true})}); await loadSharing(); sendNotification("Access revoked."); }
        catch (error) { document.querySelector("#sharingStatus").textContent = error.message; }
      });
    } else roleCell.textContent = member.role[0].toUpperCase() + member.role.slice(1);
  }
  const invitations = document.querySelector("#sentInvitationRows"); invitations.replaceChildren();
  for (const invitation of sharing.invitations) {
    const row = invitations.insertRow();
    for (const value of [invitation.username, invitation.role, new Date(invitation.expiresAt * 1000).toLocaleString()]) row.insertCell().textContent = value;
    sharingAction(row.insertCell(), "Cancel invitation", async () => {
      try { await api(`/api/invitations/${invitation.id}/cancel`, {method: "POST"}); await loadSharing(); sendNotification("Invitation cancelled."); }
      catch (error) { document.querySelector("#sharingStatus").textContent = error.message; }
    });
  }
}

document.querySelector("#sharingInviteForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/invitations", {method: "POST", body: JSON.stringify({username: document.querySelector("#inviteUsername").value, role: document.querySelector("#inviteRole").value})});
    document.querySelector("#sharingInviteForm").reset(); showFormError(document.querySelector("#sharingInviteForm"), {message: ""});
    await loadSharing(); sendNotification("Invitation sent.");
  } catch (error) { showFormError(document.querySelector("#sharingInviteForm"), error); }
});

async function loadRecipientInvitations(background = false) {
  const invitations = await api("/api/invitations", {background: background === true});
  document.querySelector("#invitationBanner").hidden = !invitations.length || currentPath === "/pending" || !browserSession.ledgerId;
  document.querySelector("#invitationBannerText").textContent = `${invitations.length} invitation(s): ` + invitations.map((invitation) => `${invitation.ledgerName} (${invitation.role})`).join(", ");
  document.querySelector("#recipientInvitations").hidden = Boolean(browserSession.ledgerId) && currentPath !== "/pending";
  const body = document.querySelector("#recipientInvitationRows"); body.replaceChildren();
  for (const invitation of invitations) {
    const row = body.insertRow();
    for (const value of [invitation.ledgerName, invitation.inviter, invitation.role, new Date(invitation.expiresAt * 1000).toLocaleString()]) row.insertCell().textContent = value;
    const actions = row.insertCell();
    for (const decision of ["accept", "decline"]) sharingAction(actions, decision === "accept" ? "Accept" : "Decline", async () => {
      if (hasLedgerDrafts() && !confirm("Discard unsaved changes before deciding this invitation?")) return;
      try {
        const result = await api(`/api/invitations/${invitation.id}/decision`, {method: "POST", body: JSON.stringify({decision})});
        if (decision === "accept") { simulatorDirtyRows.clear(); location.assign(ledgerUrl("/", result.ledgerId)); }
        else await loadRecipientInvitations();
      } catch (error) { document.querySelector("#invitationDecisionError").textContent = error.message; }
    });
  }
  if (!invitations.length) { const row = body.insertRow(); const cell = row.insertCell(); cell.colSpan = 5; cell.textContent = "No pending invitations."; }
}

function renderOutgoingOwnershipTransfer(sharing) {
  const ledgerId = browserSession.ledgerId;
  const section = document.querySelector("#ownershipTransferSettings");
  if (!section) return;
  const owner = sharing.members.find((member) => member.id === browserSession.userId && member.role === "owner");
  section.hidden = !owner || !("ownershipTransfer" in sharing);
  if (section.hidden) return;
  const transfer = sharing.ownershipTransfer;
  const candidates = sharing.members.filter((member) => member.ownershipTransferEligible === true);
  const request = document.querySelector("#requestOwnershipTransferButton");
  const cancel = document.querySelector("#cancelOwnershipTransferButton");
  request.hidden = Boolean(transfer) || !candidates.length;
  cancel.hidden = !transfer;
  document.querySelector("#outgoingOwnershipTransfer").textContent = transfer
    ? `Waiting for ${transfer.recipientUsername} to accept. Expires ${new Date(transfer.expiresAt * 1000).toLocaleString()}.`
    : candidates.length ? "" : "Add an active Member before requesting an ownership transfer.";
  request.onclick = () => openOwnershipTransfer(ledgerId, owner.username, candidates);
  cancel.onclick = transfer ? () => cancelOwnershipTransfer(cancel, transfer) : null;
}

function openOwnershipTransfer(ledgerId, ownerUsername, candidates) {
  if (offlineMode || ledgerId !== browserSession.ledgerId) return;
  const ledger = browserSession.ledgers.find((item) => item.id === ledgerId);
  if (!ledger) return;
  const form = document.querySelector("#ownershipTransferForm");
  form.reset();
  form.dataset.ledgerId = ledgerId;
  document.querySelector("#ownershipTransferLedger").textContent = ledger.name;
  document.querySelector("#ownershipTransferOwner").textContent = ownerUsername;
  const select = document.querySelector("#ownershipTransferRecipient");
  select.replaceChildren();
  option(select, "", "Select Member");
  for (const member of candidates) option(select, member.id, member.username);
  select.value = "";
  openDialog(document.querySelector("#ownershipTransferDialog"), form);
}

const ownershipTransferForm = document.querySelector("#ownershipTransferForm");
const ownershipTransferDialog = document.querySelector("#ownershipTransferDialog");
ownershipTransferDialog?.addEventListener("close", () => {
  ownershipTransferForm.reset();
  delete ownershipTransferForm.dataset.ledgerId;
});
ownershipTransferForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  if (form.writeBusy || offlineMode) return;
  const ledgerId = form.dataset.ledgerId;
  const password = document.querySelector("#ownershipTransferPassword");
  const currentPassword = password.value;
  password.value = "";
  if (!ledgerId || ledgerId !== browserSession.ledgerId) {
    showFormError(form, {message: "The selected ledger changed. Reopen the transfer form."});
    return;
  }
  const recipientUserId = document.querySelector("#ownershipTransferRecipient").value;
  const button = form.querySelector("button[type='submit']");
  const status = document.querySelector("#ownershipTransferStatus");
  button.disabled = form.writeBusy = true;
  try {
    await api("/api/sharing/ownership-transfer", {
      method: "POST",
      headers: {"X-Ledger-ID": ledgerId},
      body: JSON.stringify({recipientUserId, currentPassword}),
    });
    ownershipTransferDialog.close();
    status.textContent = "Ownership transfer requested.";
    await refreshAfterSave(loadSharing, "Transfer requested. Couldn’t refresh Ledger & Sharing.");
  } catch (error) {
    showFormError(form, error);
  } finally {
    button.disabled = form.writeBusy = false;
  }
});

async function cancelOwnershipTransfer(button, transfer) {
  if (button.disabled || offlineMode || transfer.ledgerId !== browserSession.ledgerId) return;
  const status = document.querySelector("#ownershipTransferStatus");
  button.disabled = true;
  try {
    await api(`/api/sharing/ownership-transfer/${transfer.id}/cancel`, {
      method: "POST", headers: {"X-Ledger-ID": transfer.ledgerId},
    });
    status.textContent = "Ownership transfer cancelled.";
    await refreshAfterSave(loadSharing, "Transfer cancelled. Couldn’t refresh Ledger & Sharing.");
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

let ownershipTransferRequest = 0;
let ownershipTransferDecisionBusy = false;

async function loadRecipientOwnershipTransfers(background = false) {
  const ledgerId = browserSession?.ledgerId;
  if (offlineMode || !ledgerId || !["/", "/pending"].includes(currentPath) || ownershipTransferDecisionBusy) return;
  const banner = document.querySelector("#ownershipTransferBanner");
  if (!banner) return;
  const request = ++ownershipTransferRequest;
  let transfers;
  try {
    transfers = await api("/api/ownership-transfers", {background});
  } catch (error) {
    if (error.status !== 404) throw error;
    // The previous server can serve a newly updated browser bundle before it restarts.
    transfers = [];
  }
  if (request !== ownershipTransferRequest || ledgerId !== browserSession?.ledgerId || offlineMode) return;
  banner.hidden = currentPath !== "/" || !transfers.length;
  document.querySelector("#ownershipTransferBannerText").textContent = transfers.map((transfer) => transfer.ledgerName).join(", ");
  const errorMessage = document.querySelector("#ownershipTransferDecisionError");
  document.querySelector("#recipientOwnershipTransfers").hidden = currentPath !== "/pending" || (!transfers.length && !errorMessage.textContent);
  const body = document.querySelector("#recipientOwnershipTransferRows");
  body.replaceChildren();
  for (const transfer of transfers) {
    const row = body.insertRow();
    for (const value of [transfer.ledgerName, transfer.ownerUsername, new Date(transfer.expiresAt * 1000).toLocaleString()]) row.insertCell().textContent = value;
    const actions = row.insertCell();
    sharingAction(actions, "Accept ownership", () => decideReceivedOwnershipTransfer(transfer, "accept"));
    sharingAction(actions, "Decline", () => decideReceivedOwnershipTransfer(transfer, "decline"));
  }
}

async function decideReceivedOwnershipTransfer(transfer, decision) {
  if (ownershipTransferDecisionBusy || offlineMode) return;
  if (decision === "accept" && hasLedgerDrafts() && !confirm("Discard unsaved changes and accept ownership?")) return;
  const errorMessage = document.querySelector("#ownershipTransferDecisionError");
  const buttons = document.querySelectorAll("#recipientOwnershipTransferRows button");
  errorMessage.textContent = "";
  ownershipTransferDecisionBusy = true;
  ownershipTransferRequest += 1;
  for (const button of buttons) button.disabled = true;
  try {
    const result = await api(`/api/ownership-transfers/${transfer.id}/decision`, {
      method: "POST", body: JSON.stringify({decision}),
    });
    if (decision === "accept") {
      simulatorDirtyRows.clear();
      location.assign(ledgerUrl("/", result.ledgerId));
      return;
    }
    sendNotification("Ownership transfer declined.");
  } catch (error) {
    errorMessage.textContent = error.message;
  } finally {
    ownershipTransferDecisionBusy = false;
    for (const button of buttons) button.disabled = offlineMode;
  }
  await loadRecipientOwnershipTransfers().catch(() => {});
}

async function checkOwnershipTransfers() {
  try {
    await loadRecipientOwnershipTransfers(true);
    if (currentPath === "/settings" && location.hash === "#ledger-sharing" && browserSession?.role === "owner"
        && ownershipTransferDialog && !ownershipTransferDialog.open && !document.querySelector("#cancelOwnershipTransferButton").disabled) {
      renderOutgoingOwnershipTransfer(await api("/api/sharing", {background: true}));
    }
  } catch { /* Keep the last confirmed transfer status until the next check. */ }
}

for (const button of document.querySelectorAll("[data-create-ledger]")) button.addEventListener("click", () => {
  const form = document.querySelector("#createLedgerForm"); form.reset();
  document.querySelector("#newLedgerName").disabled = false;
  document.querySelector("#newLedgerName").value = browserSession.defaultLedgerName || "";
  openDialog(document.querySelector("#createLedgerDialog"), form);
});
document.querySelector("#createLedgerForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (hasLedgerDrafts(true) && !confirm("Discard unsaved changes and create a new ledger?")) return;
  try {
    const result = await api("/api/ledgers", {method: "POST", body: JSON.stringify({name: document.querySelector("#newLedgerName").value})});
    simulatorDirtyRows.clear(); location.assign(ledgerUrl("/", result.id));
  } catch (error) { showFormError(document.querySelector("#createLedgerForm"), error); }
});
document.querySelector("#noLedgerLogout").addEventListener("click", () => document.querySelector("#logOutButton").click());

function preserveLedgerLinks(root = document) {
  if (!browserSession?.ledgerId) return;
  const links = [...root.querySelectorAll("a[href]")];
  if (root.matches?.("a[href]")) links.push(root);
  for (const link of links) {
    const target = new URL(link.href, location.href);
    if (!link.getAttribute("href").startsWith("#") && target.origin === location.origin && ["/", "/new-transaction", "/new-transfer", "/transactions", "/budget", "/simulator", "/settings", "/pending", "/api/backup", "/api/package", "/api/package-no-db"].includes(target.pathname)) link.href = ledgerUrl(target);
  }
}

let appWorkerPromise = null;
function applicationWorker() {
  if (!window.isSecureContext || !("serviceWorker" in navigator)) return Promise.resolve(null);
  if (!appWorkerPromise) appWorkerPromise = navigator.serviceWorker.register("/service-worker.js").then(() => navigator.serviceWorker.ready).catch(() => null);
  return appWorkerPromise;
}

let notificationPermissionCheckPromise = null;

async function reconcileNotificationPermission() {
  if (notificationPermissionCheckPromise) return notificationPermissionCheckPromise;
  if (!browserSession || offlineMode || navigator.onLine === false || document.visibilityState !== "visible" || !window.isSecureContext || !("Notification" in window) || !("serviceWorker" in navigator) || !("PushManager" in window)) return;
  if (!["denied", "default"].includes(Notification.permission)) return;
  notificationPermissionCheckPromise = (async () => {
    try {
      // Permission covers this browser origin, so remove only this installation across ledgers.
      await api("/api/account/notifications/disable", {background: true, method: "POST", body: JSON.stringify({currentDevice: true})});
      if (currentPath === "/settings") {
        await loadAccountNotifications(true);
        await refreshPushSettings();
      }
    } catch (error) {
      if (currentPath === "/settings") document.querySelector("#accountNotificationsError").textContent = "Couldn't update notification permission. Reconnect or return to the app to retry.";
    }
  })();
  try { await notificationPermissionCheckPromise; }
  finally { notificationPermissionCheckPromise = null; }
}

async function refreshPushSettings() {
  if (!["owner", "member"].includes(browserSession?.role)) return;
  const status = document.querySelector("#pushPermissionStatus"), enable = document.querySelector("#enablePushButton");
  const ledger = browserSession.ledgers.find((ledger) => ledger.id === browserSession.ledgerId);
  document.querySelector("#pushLedgerName").textContent = ledger?.label || "Current ledger";
  enable.hidden = false;
  if (!OfflineFinance.policy.pushNotificationsEnabled) {
    status.textContent = "Push notifications are disabled by the administrator.";
    enable.hidden = true;
    return;
  }
  const supported = window.isSecureContext && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  enable.disabled = !supported || Notification.permission === "denied";
  if (!supported) { status.textContent = "Notifications are unsupported here. Use HTTPS and a supported browser; on iPhone or iPad open the installed Home Screen app."; return; }
  if (Notification.permission === "denied") { status.textContent = "Blocked. Allow notifications in your browser or device settings, then try again."; return; }
  const registration = await applicationWorker();
  if (!registration) { status.textContent = "Notifications unavailable. Check the connection and retry."; return; }
  const subscription = await registration.pushManager.getSubscription();
  const settings = await api("/api/push", {background: true});
  const enrolled = subscription && settings.endpoints.includes(subscription.endpoint);
  // Refresh the public sender origin for existing enrollments after a server update.
  if (enrolled) await api("/api/push", {background: true, method: "POST", body: JSON.stringify({endpoint: subscription.endpoint, keys: subscription.toJSON().keys})});
  status.textContent = enrolled ? "Enabled for this ledger." : "Not enabled for this ledger.";
  enable.hidden = Boolean(enrolled);
}

document.querySelector("#enablePushButton").addEventListener("click", async () => {
  const button = document.querySelector("#enablePushButton");
  button.disabled = true;
  try {
    if (!OfflineFinance.policy.pushNotificationsEnabled) throw new Error("Push notifications are disabled by the administrator.");
    // Request directly from the gesture, before any network awaits (iOS requirement).
    const permission = await Notification.requestPermission();
    if (permission !== "granted") { await reconcileNotificationPermission(); await refreshPushSettings(); return; }
    await notificationPermissionCheckPromise;
    const registration = await applicationWorker();
    if (!registration) throw new Error("Notifications unavailable. Check the connection and retry.");
    const settings = await api("/api/push");
    const encoded = settings.publicKey.replace(/-/g, "+").replace(/_/g, "/");
    const key = Uint8Array.from(atob(encoded + "=".repeat((4 - encoded.length % 4) % 4)), (character) => character.charCodeAt(0));
    const subscription = await registration.pushManager.getSubscription() || await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key});
    await api("/api/push", {method: "POST", body: JSON.stringify({endpoint: subscription.endpoint, keys: subscription.toJSON().keys})});
    await refreshPushSettings();
    await loadAccountNotifications();
  } catch (error) { document.querySelector("#pushPermissionStatus").textContent = error.message; }
  finally { button.disabled = false; }
});
if ("serviceWorker" in navigator) navigator.serviceWorker.addEventListener("message", (event) => {
  if (event.data?.type === "pending-arrival" && event.data.ledgerId === browserSession?.ledgerId) refreshPendingCount().catch(() => {});
  if (event.data?.type === "invitation-arrival" && browserSession && !offlineMode) loadRecipientInvitations(true).catch(() => {});
});

let offlineMode = false;
let offlineRecovery = false;
let offlineColdStart = false;
let offlineSnapshot = null;
let offlineRecoveryPromise = null;
const offlineDisabledControls = new Map();

function savedDashboardControls() {
  const result = {};
  for (const id of ["dashboardPeriod", "dashboardBreakdown", "dashboardStartDate", "dashboardEndDate", "hideZeroBalances"]) {
    const control = document.getElementById(id);
    result[id] = {value: control.value, checked: control.checked, options: control.options ? [...control.options].map((item) => ({value: item.value, label: item.textContent})) : null};
  }
  return result;
}
async function cacheDashboard() {
  if (!lastDashboard || offlineMode || dashboardQuery() !== lastDashboardQuery) return;
  try { await OfflineFinance.save(browserSession, lastDashboard, savedDashboardControls()); }
  catch { /* Storage refusal or eviction does not prevent online operation. */ }
}
function restoreDashboardControls(snapshot) {
  for (const [id, saved] of Object.entries(snapshot.controls)) {
    const control = document.getElementById(id);
    if (saved.options && id === "dashboardPeriod") {
      setLastYearOption(control, snapshot.dashboard?.lastYearAvailable);
      setFiscalPeriodOptions(control, saved.value);
      replaceNamedMonthOptions(control, saved.options.filter((item) => item.value.startsWith("month:")));
    } else if (saved.options) {
      control.replaceChildren();
      for (const item of saved.options) option(control, item.value, item.label);
    }
    control.value = saved.value;
    if (typeof saved.checked === "boolean") control.checked = saved.checked;
  }
  document.querySelector("#dashboardCustomDates").hidden = document.querySelector("#dashboardPeriod").value !== "custom";
  showDashboardBreakdown(document.querySelector("#dashboardBreakdown").value);
}
function disableOfflineControls() {
  for (const link of document.querySelectorAll("a:not(.settingsLink):not(#cachedDashboardLink):not(#dashboardNavigationLink)")) {
    if (!link.hasAttribute("data-offline-disabled")) {
      link.dataset.offlineDisabled = link.getAttribute("aria-disabled") || "";
      link.setAttribute("aria-disabled", "true");
    }
  }
  for (const control of document.querySelectorAll("input, select, textarea, button")) {
    if (["ledgerSelect", "clearOfflineButton", "dashboardSpendingToggle", "printDashboardButton"].includes(control.id) || control.hasAttribute("data-close") || control.matches(".savingsGoalDisclosure")) continue;
    if (!offlineDisabledControls.has(control)) offlineDisabledControls.set(control, control.disabled);
    control.disabled = true;
  }
}
function offlineUpdatedLabel(savedAt, currentDate = new Date(), locale = "en-US") {
  const savedDate = new Date(savedAt);
  if (Number.isNaN(savedDate.getTime())) return "Updated time unavailable";
  const time = savedDate.toLocaleTimeString(locale, {hour: "numeric", minute: "2-digit"});
  if (localCalendarDate(savedDate) === localCalendarDate(currentDate)) return `Updated ${time}`;
  const dateOptions = {month: "short", day: "numeric"};
  if (savedDate.getFullYear() !== currentDate.getFullYear()) dateOptions.year = "numeric";
  return `Updated ${savedDate.toLocaleDateString(locale, dateOptions)}, ${time}`;
}
function offlineStatus(snapshot) {
  const navigation = document.querySelector("#offlineNavigation");
  navigation.replaceChildren(document.createTextNode("Offline"));
  if (snapshot) {
    const timestamp = document.createElement("time");
    timestamp.dateTime = snapshot.savedAt;
    timestamp.textContent = offlineUpdatedLabel(snapshot.savedAt, new Date(), snapshot.session.ledgerPreferences?.locale);
    timestamp.title = new Date(snapshot.savedAt).toLocaleString();
    navigation.append(document.createTextNode(" · "), timestamp);
  } else navigation.append(document.createTextNode(" · Dashboard unavailable"));
  navigation.hidden = false;
  document.querySelector("#mainNavigation").hidden = false;
  for (const link of document.querySelectorAll(".onlineNavigationLink")) link.hidden = true;
  const dashboardLink = document.querySelector("#dashboardNavigationLink");
  dashboardLink.setAttribute("aria-disabled", snapshot ? "false" : "true");
  if (snapshot) dashboardLink.href = ledgerUrl("/", snapshot.ledgerId);
  const dashboardVisible = !document.querySelector("#dashboardPage").hidden;
  if (dashboardVisible) dashboardLink.setAttribute("aria-current", "page");
  else dashboardLink.removeAttribute("aria-current");
  const settingsLink = document.querySelector("header .settingsLink");
  const settingsVisible = !document.querySelector("#offlineSettings").hidden;
  if (settingsVisible) settingsLink.setAttribute("aria-current", "page");
  else settingsLink.removeAttribute("aria-current");
  if (dashboardVisible || settingsVisible) document.title = `No Part Finance - ${(dashboardVisible ? dashboardLink : settingsLink).textContent}`;
  document.querySelector("#offlineCacheStatus").textContent = snapshot ? `Offline · Last updated ${new Date(snapshot.savedAt).toLocaleString()}` : "Offline · No saved Dashboard available";
}
async function openCachedDashboard() {
  if (!offlineSnapshot) return;
  if (hasLedgerDrafts() && !confirm("Discard unsaved changes and view the cached Dashboard?")) return;
  for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
  simulatorDirtyRows.clear();
  history.replaceState({}, "", ledgerUrl("/", offlineSnapshot.ledgerId));
  offlineColdStart = true;
  await showOfflineDashboard(offlineSnapshot);
}
async function showOfflineDashboard(snapshot) {
  offlineSnapshot = snapshot;
  if (snapshot) {
    browserSession = snapshot.session;
    document.body.dataset.role = snapshot.session.role;
    document.querySelector("#auditorBanner").hidden = snapshot.session.role !== "auditor";
    restoreDashboardControls(snapshot);
    renderDashboard(snapshot.dashboard);
    lastDashboard = snapshot.dashboard;
  }
  const visiblePageId = snapshot ? "dashboardPage" : "offlineSettings";
  for (const page of document.querySelectorAll("main > section")) page.hidden = page.id !== visiblePageId;
  offlineStatus(snapshot);
  if (!snapshot) document.querySelector("#offlineCacheStatus").textContent = "Offline Dashboard unavailable. Reconnect to save a fresh snapshot.";
  disableOfflineControls();
  await configureOfflineLedgers();
}
async function configureOfflineLedgers() {
  const {snapshots} = await OfflineFinance.available(browserSession?.userId);
  const selector = document.querySelector("#ledgerSelect"); selector.replaceChildren();
  const known = [...(browserSession?.ledgers || [])];
  for (const snapshot of snapshots) if (!known.some((item) => item.id === snapshot.ledgerId)) {
    known.push(snapshot.session.ledgers.find((item) => item.id === snapshot.ledgerId) || {id: snapshot.ledgerId, label: snapshot.ledgerId});
  }
  for (const ledger of known) {
    const cached = snapshots.some((item) => item.ledgerId === ledger.id);
    const item = option(selector, ledger.id, `${ledger.label}${cached ? "" : " — Unavailable offline"}`);
    item.disabled = !cached;
  }
  selector.value = browserSession?.ledgerId || "";
  selector.disabled = snapshots.length <= 1;
  document.querySelector("#ledgerSelectLabel").hidden = known.length === 0;
}
async function enterOffline() {
  if (offlineMode) return;
  closeTransactionActions();
  offlineMode = true;
  cachedBalanceSnapshot = null;
  document.body.dataset.cachedBalances = "false";
  document.body.dataset.offline = "true";
  offlineColdStart = !lifecycleReady;
  document.querySelector("#invitationBanner").hidden = true;
  const transferBanner = document.querySelector("#ownershipTransferBanner");
  if (transferBanner) transferBanner.hidden = true;
  if (ownershipTransferDialog?.open && !ownershipTransferForm.writeBusy) ownershipTransferDialog.close();
  dashboardRefreshLabel("");
  document.querySelector("#dashboardRefreshRetry").hidden = true;
  closeNotification();
  let cached;
  try { cached = await OfflineFinance.available(browserSession?.userId); } catch { cached = {snapshots: []}; }
  const requested = browserSession?.ledgerId || new URL(location.href).searchParams.get("ledger") || cached.active?.ledgerId;
  const snapshot = cached.snapshots.find((item) => item.ledgerId === requested) || cached.snapshots[0];
  offlineSnapshot = snapshot || null;
  if (offlineColdStart || currentPath === "/") {
    await showOfflineDashboard(snapshot);
    if (currentPath !== "/" && currentPath !== "/settings") document.querySelector("#ledgerSwitchError").textContent = "This page needs a connection. Showing the cached Dashboard.";
  } else {
    offlineStatus(snapshot);
    disableOfflineControls();
    await configureOfflineLedgers();
  }
  if (currentPath === "/settings") {
    for (const page of document.querySelectorAll("main > section")) page.hidden = page.id !== "offlineSettings";
    offlineStatus(offlineSnapshot);
  }
  lifecycleReady = true;
  scheduleVisibleCheck();
}
async function recoverOffline() {
  if (!offlineMode || offlineRecoveryPromise || document.visibilityState !== "visible") return offlineRecoveryPromise;
  offlineRecoveryPromise = (async () => {
    offlineRecovery = true;
    try {
      const selectedLedger = browserSession?.ledgerId;
      const session = await api("/api/session", {background: true});
      if (!session.ledgerId || selectedLedger && session.ledgerId !== selectedLedger) {
        await OfflineFinance.clear(browserSession?.userId, selectedLedger);
        location.assign("/sign-in"); return;
      }
      const dashboard = await api(`/api/dashboard?${dashboardQuery()}&includeSavingsGoals=true`, {background: true});
      browserSession = session;
      await initializeDashboardPeriods(true);
      offlineMode = false;
      await reconcileNotificationPermission();
      document.body.dataset.offline = "false";
      for (const [control, disabled] of offlineDisabledControls) if (control.isConnected) control.disabled = disabled;
      offlineDisabledControls.clear();
      updateDashboardCustomDates();
      for (const link of document.querySelectorAll("a[data-offline-disabled]")) {
        if (link.dataset.offlineDisabled) link.setAttribute("aria-disabled", link.dataset.offlineDisabled);
        else link.removeAttribute("aria-disabled");
        delete link.dataset.offlineDisabled;
      }
      document.querySelector("#offlineNavigation").hidden = true;
      document.querySelector("#mainNavigation").hidden = false;
      for (const link of document.querySelectorAll(".onlineNavigationLink")) link.hidden = false;
      document.querySelector("#dashboardNavigationLink").removeAttribute("aria-disabled");
      document.querySelector("#offlineSettings").hidden = true;
      document.querySelector("#ledgerSelect").disabled = false;
      document.body.dataset.role = session.role;
      if (session.role === "auditor") applyAuditorControls();
      renderDashboard(dashboard);
      lastDashboard = dashboard; lastDashboardQuery = dashboardQuery(); dashboardCurrentDate = dashboard.currentDate;
      await cacheDashboard();
      if (offlineColdStart) { location.replace(ledgerUrl(location.pathname === "/settings" ? "/settings#system" : "/")); return; }
      if (currentPath === "/settings") { document.querySelector("#settingsPage").hidden = false; showSettingsSection(); }
    } catch { /* Remain read-only until an authenticated server refresh succeeds. */ }
    finally { offlineRecovery = false; offlineRecoveryPromise = null; }
  })();
  return offlineRecoveryPromise;
}
window.addEventListener("offline", () => { if (lifecycleReady) enterOffline(); });
window.addEventListener("focus", () => { reconcileNotificationPermission(); });
window.addEventListener("online", () => {
  if (offlineMode) recoverOffline();
  else { reconcileNotificationPermission(); checkVisiblePage(true); }
});
document.addEventListener("submit", (event) => {
  if (offlineMode) { event.preventDefault(); event.stopImmediatePropagation(); }
}, true);
document.addEventListener("click", (event) => {
  if (!offlineMode) return;
  const link = event.target.closest("a");
  if (!link) return;
  event.preventDefault(); event.stopImmediatePropagation();
  if (link.classList.contains("settingsLink")) {
    for (const page of document.querySelectorAll("main > section")) page.hidden = page.id !== "offlineSettings";
    offlineStatus(offlineSnapshot);
  } else if (["cachedDashboardLink", "dashboardNavigationLink"].includes(link.id)) openCachedDashboard();
}, true);
document.querySelector("#ledgerSelect").addEventListener("change", async (event) => {
  if (!offlineMode) return;
  event.stopImmediatePropagation();
  const ledgerId = event.target.value;
  if (hasLedgerDrafts() && !confirm("Discard unsaved changes and switch ledgers?")) { event.target.value = browserSession.ledgerId; return; }
  const {snapshots} = await OfflineFinance.available(browserSession.userId);
  const snapshot = snapshots.find((item) => item.ledgerId === ledgerId);
  if (snapshot) {
    for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
    simulatorDirtyRows.clear();
    history.replaceState({}, "", ledgerUrl("/", ledgerId));
    await showOfflineDashboard(snapshot);
    offlineColdStart = true;
  }
}, true);
document.querySelector("#clearOfflineButton").addEventListener("click", async () => {
  await OfflineFinance.clear(browserSession?.userId);
  offlineSnapshot = null; lastDashboard = null;
  await showOfflineDashboard(null);
});

async function refreshOnlineCacheStatus() {
  const status = document.querySelector("#onlineCacheStatus");
  if (!OfflineFinance.policy.pwaOfflineEnabled) {
    status.textContent = "Offline Dashboard is disabled by the administrator.";
    document.querySelector("#onlineClearOfflineButton").hidden = true;
    return;
  }
  document.querySelector("#onlineClearOfflineButton").hidden = false;
  try {
    const {snapshots} = await OfflineFinance.available(browserSession?.userId);
    status.textContent = snapshots.length ? `${snapshots.length} saved Dashboard snapshot(s) on this installation.` : "No saved Dashboard. Open Dashboard online to prepare offline access.";
  } catch { status.textContent = "Offline storage unavailable in this browser."; }
}
document.querySelector("#onlineClearOfflineButton").addEventListener("click", async () => {
  try { await OfflineFinance.clear(browserSession?.userId); await refreshOnlineCacheStatus(); }
  catch { document.querySelector("#onlineCacheStatus").textContent = "Could not clear offline data. Check browser storage settings."; }
});

start().catch(async (error) => {
  if (error.code === "connection") await enterOffline();
  else document.querySelector("main").textContent = error.message;
});
