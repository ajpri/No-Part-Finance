let accounts = [];
let categories = [];
let transactions = [];
let templates = [];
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
let pendingLatestId = null;
let pendingToastVisible = false;
let lastDashboard = null;
let lastDashboardQuery = null;
let cachedBalanceSnapshot = null;
let pendingDecisionBusy = false;
const pendingSummaryState = {all: {requestId: 0, signature: null}, selected: {requestId: 0, signature: null}};
const currentPath = window.location.pathname;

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
  yearToDate: "year-to-date",
  last30Days: "last-30-days",
  custom: "custom",
};

function dollars(amountCents, signed = false) {
  const sign = amountCents < 0 ? "-" : signed && amountCents > 0 ? "+" : "";
  return `${sign}$${(Math.abs(amountCents) / 100).toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2})}`;
}

function friendlyCalendarDate(isoDate) {
  const match = String(isoDate ?? "").match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!match) return isoDate;
  const [, year, month, day] = match;
  const monthName = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][Number(month) - 1];
  if (!monthName) return isoDate;
  const result = `${monthName} ${Number(day)}`;
  return Number(year) === new Date().getFullYear() ? result : `${result}, ${year}`;
}

function submittedMoneyValue(rawValue) {
  return String(rawValue ?? "").trim();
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
    prefix.textContent = "$";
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
    const account = accounts.find((item) => item.id === Number(accountId));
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

function simulatorSelect(rows, placeholder, value) { const select=document.createElement("select"); setOptions(select, rows, placeholder, value); return select; }
function simulatorAccountSelect(rows, placeholder, value) { const select=document.createElement("select"); setAccountOptions(select, rows, placeholder, value); return select; }
function simulatorDraftFromRow(row) {
  const rowType=row.cells[0].querySelector("select").value; const accountSelects=row.cells[2].querySelectorAll("select");
  return {rowType,selectedTemplateId:row.cells[1].querySelector("select")?.value||"",fromAccountId:rowType==="income"?null:accountSelects[0]?.value,toAccountId:rowType==="income"?accountSelects[0]?.value:accountSelects[1]?.value,label:row.cells[3].querySelector("input")?.value,amountValue:row.cells[4].querySelector("input")?.value};
}
function activeSimulatorDirtyRows() {
  for (const row of simulatorDirtyRows) if (!row.isConnected || !row.classList.contains("unsavedRow")) simulatorDirtyRows.delete(row);
  return [...simulatorDirtyRows].filter((row) => !row.classList.contains("hangingRow"));
}
function preservedSimulatorDrafts(excludedRow = null) {
  return activeSimulatorDirtyRows().filter((row) => row !== excludedRow).map((row) => ({
    id: row.dataset.id ? Number(row.dataset.id) : null,
    categoryId: row.dataset.categoryId ? Number(row.dataset.categoryId) : null,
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
  const originalSaved = {
    ...(originalSavedRow || saved)
  };
  let previousKind = saved.rowType || "";
  let retainedTransferAmount = saved.rowType === "transfer" && saved.amountCents ? (saved.amountCents / 100).toFixed(2) : saved.rowType === "payoff" && saved.effectiveAmountCents !== undefined ? (saved.effectiveAmountCents / 100).toFixed(2) : saved.amountValue || "";
  const type = simulatorSelect([{
    id: "live",
    name: "Live balance",
    active: true
  }, {
    id: "income",
    name: "Income",
    active: true
  }, {
    id: "spend",
    name: "Spend",
    active: true
  }, {
    id: "transfer",
    name: "Transfer",
    active: true
  }, {
    id: "payoff",
    name: "Payoff",
    active: true
  }, {
    id: "buffer",
    name: "Buffer",
    active: true
  }], "Select type", saved.rowType);
  tr.insertCell().append(type);
  const templateCell = tr.insertCell(),
    accountCell = tr.insertCell(),
    labelCell = tr.insertCell(),
    amountCell = tr.insertCell(),
    actions = tr.insertCell();
  amountCell.className = "amount";
  if (saved.executed) {
    tr.classList.add("simulatorExecutedRow");
    type.disabled = true;
    templateCell.textContent = "—";
    const accountName = (id) => accounts.find((account) => account.id === Number(id))?.name || "—";
    accountCell.textContent = ["transfer", "payoff"].includes(saved.rowType) ? `${accountName(saved.fromAccountId)} → ${accountName(saved.toAccountId)}` : accountName(saved.rowType === "income" ? saved.toAccountId : saved.fromAccountId);
    labelCell.textContent = saved.label || "—";
    amountCell.textContent = dollars(saved.effectiveAmountCents || 0);
    const edit = document.createElement("button");
    edit.type = "button";
    edit.textContent = "Edit";
    edit.addEventListener("click", () => openSimulatorRowDialog(saved));
    actions.append(edit);
    bodyAppend(tr);
    return;
  }

  function rebuild() {
    const kind = type.value;
    templateCell.replaceChildren();
    accountCell.replaceChildren();
    labelCell.replaceChildren();
    amountCell.replaceChildren();
    if (!kind) {
      for (const cell of [templateCell, accountCell, labelCell, amountCell]) cell.textContent = "";
      return;
    }
    if (["income", "spend"].includes(kind)) {
      const compatible = activeTemplates().filter((item) => !item.categoryId || categories.find((c) => c.id === item.categoryId)?.reportingRole === (kind === "income" ? "income" : "expense"));
      const use = simulatorSelect(compatible, "None", saved.selectedTemplateId || "");
      use.className = "rowTemplate";
      templateCell.append(use);
      use.addEventListener("change", () => {
        const item = templates.find((x) => x.id === Number(use.value));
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
    const currentAccount = kind === "income" ? saved.toAccountId : saved.fromAccountId;
    const allowed = accounts.filter((a) => kind === "buffer" ? a.active : (a.active || a.id === Number(currentAccount))).filter((a) => kind === "transfer" || a.accountClass !== "system").filter((a) => (!["live", "payoff", "buffer"].includes(kind)) || a.accountClass === "cash");
    const first = simulatorAccountSelect(allowed, "Select account", currentAccount);
    first.className = "fromAccount";
    accountCell.append(first);
    if (["transfer", "payoff"].includes(kind)) {
      const destinations = accounts.filter((a) => a.active || a.id === Number(saved.toAccountId)).filter((a) => kind !== "payoff" || a.accountClass === "credit");
      const second = simulatorAccountSelect(destinations, "Select account", saved.toAccountId);
      second.className = "toAccount";
      second.addEventListener("change", () => {
        const destination = accounts.find((account) => account.id === Number(second.value));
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
    if (kind === "live") {
      labelCell.textContent = "—";
      const account = accounts.find((a) => a.id === Number(currentAccount));
      amountCell.textContent = account ? dollars(account.balanceCents) : "—";
    } else {
      const label = document.createElement("input");
      label.value = saved.label || "";
      labelCell.append(label);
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

  function mark() {
    simulatorDirtyRows.add(tr);
    tr.classList.add("unsavedRow");
    save.hidden = false;
    if (tr.dataset.id) cancel.hidden = false;
    if (typeof record !== "undefined") record.hidden = true;
  }
  tr.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && tr.dataset.id && tr.classList.contains("unsavedRow") && event.target.matches('input[type="text"], input:not([type]), input[type="number"], input[type="date"]')) {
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
    const previousFrom = previousKind === "income" ? null : accountSelects[0]?.value;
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
  const save = document.createElement("button");
  save.type = "button";
  save.textContent = "Save Row";
  save.hidden = Boolean(saved.id) && !dirty;
  save.addEventListener("click", () => saveSimulatorWorksheetRow(tr));
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.textContent = "Cancel Changes";
  cancel.hidden = !dirty;
  cancel.addEventListener("click", () => {
    simulatorDirtyRows.delete(tr);
    tr.classList.remove("unsavedRow");
    saved = {
      ...originalSaved
    };
    previousKind = saved.rowType || "";
    retainedTransferAmount = saved.rowType === "transfer" && saved.amountCents ? (saved.amountCents / 100).toFixed(2) : saved.rowType === "payoff" && saved.effectiveAmountCents !== undefined ? (saved.effectiveAmountCents / 100).toFixed(2) : "";
    type.value = saved.rowType || "";
    if (saved.categoryId) tr.dataset.categoryId = saved.categoryId;
    else delete tr.dataset.categoryId;
    rebuild();
    save.hidden = true;
    cancel.hidden = true;
    record.hidden = false;
  });
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "destructiveButton";
  remove.textContent = "Delete";
  remove.addEventListener("click", () => deleteSimulatorWorksheetRow(tr));
  const edit = document.createElement("button");
  edit.type = "button";
  edit.textContent = "Edit";
  edit.addEventListener("click", () => openSimulatorRowDialog(saved));
  const record = document.createElement("button");
  record.type = "button";
  record.className = "positiveAction";
  record.textContent = ["income", "spend"].includes(saved.rowType) ? "+ Transaction" : "+ Transfer";
  record.hidden = dirty;
  record.addEventListener("click", () => recordSimulatorRow(saved));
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

function recordSimulatorRow(row) {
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
function openSimulatorRowDialog(row) {
  const form = document.querySelector("#simulatorRowForm");
  form.reset();
  form.dataset.rowType = row.rowType;
  const summary = document.querySelector("#simulatorRowSummary");
  summary.replaceChildren();
  const accountName = (id) => accounts.find((item) => item.id === Number(id))?.name || "—";
  const details = [
    ["Type", row.rowType === "live" ? "Live balance" : row.rowType[0].toUpperCase() + row.rowType.slice(1)],
    ["Status", row.executed ? "Executed" : "Planned"]
  ];
  if (row.rowType === "income") details.push(["Account", accountName(row.toAccountId)]);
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
  const planningOnly = ["live", "buffer"].includes(row.rowType);
  document.querySelector("#simulatorEditRowId").value = row.id;
  document.querySelector("#simulatorExecuted").checked = Boolean(row.executed);
  document.querySelector("#simulatorExecutedLabel").hidden = planningOnly;
  document.querySelector("#simulatorExecutedHelp").hidden = planningOnly;
  document.querySelector("#simulatorExecuted").disabled = Boolean(row.executedTransactionId);
  document.querySelector("#saveSimulatorExecution").hidden = planningOnly || Boolean(row.executedTransactionId);
  document.querySelector("#simulatorManualExecutionMessage").hidden = !(row.executed && !row.executedTransactionId);
  const duplicate = document.querySelector("#duplicateSimulatorRowButton");
  duplicate.hidden = row.rowType === "live";
  duplicate.onclick = () => {
    appendSimulatorRow({
      rowType: row.rowType,
      fromAccountId: row.fromAccountId,
      toAccountId: row.toAccountId,
      label: row.label,
      amountValue: ((row.effectiveAmountCents || row.amountCents || 0) / 100).toFixed(2),
      categoryId: row.categoryId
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
  const row = simulator.plan.rows.find((item) => item.id === Number(rowId));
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
  const type = row.cells[0].querySelector("select").value;
  const selects = row.cells[2].querySelectorAll("select");
  const payload = {
    rowType: type,
    fromAccountId: type === "income" ? null : selects[0]?.value,
    toAccountId: type === "income" ? selects[0]?.value : selects[1]?.value,
    categoryId: row.dataset.categoryId || null,
    label: row.cells[3].querySelector("input")?.value,
    amount: row.cells[4].querySelector("input")?.value
  };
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
  document.querySelector("#simulatorUnallocated").textContent = dollars(t.unallocatedMoneyCents);
  const excludeBuffer = document.querySelector("#excludeBufferFromProjectedBalances").checked;
  const body = document.querySelector("#simulatorResultRows");
  body.replaceChildren();
  for (const a of p.results) {
    const row = body.insertRow();
    if (a.accountClass === "credit") row.classList.add("creditResultRow");
    const name = row.insertCell();
    name.append(a.name + (a.active ? "" : " (archived)"));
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
      await loadSimulator(Number(editPlanId), preservedDrafts);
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
  const {background, readOnly, ...requestOptions} = options;
  const isWrite = method !== "GET" && !readOnly;
  try { response = await fetch(path, {...requestOptions, headers: {"Content-Type": "application/json", ...(background === true ? {"X-Background-Request": "true"} : {}), ...(browserSession ? {"X-CSRF-Token": browserSession.csrfToken} : {}), ...((browserSession?.ledgerId || new URL(location.href).searchParams.get("ledger")) ? {"X-Ledger-ID": browserSession?.ledgerId || new URL(location.href).searchParams.get("ledger")} : {}), ...options.headers}}); }
  catch {
    if (lifecycleReady && !offlineRecovery) await enterOffline().catch(() => {});
    const error = new Error(isWrite ? "Result unconfirmed. Check before retrying." : "Can’t connect. Try again.");
    error.code = "connection";
    error.unconfirmed = isWrite;
    throw error;
  }
  const result = await response.json().catch(() => null);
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
  dialog.showModal();
}

async function loadReferenceData() {
  [accounts, categories, templates] = await Promise.all([api("/api/accounts"), api("/api/categories"), api("/api/templates")]);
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
  return accounts.filter((account) => account.accountClass !== "system" && (account.active || account.id === Number(currentId)));
}

function transferAccountsWith(currentId = null) {
  return accounts.filter((account) => account.active || account.id === Number(currentId));
}

function selectableCategoriesWith(currentId = null) {
  return categories.filter((category) => !category.hasChildren && (category.active || category.id === Number(currentId)));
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
    ? records.filter((record) => /^id:[1-9]\d*$/.test(reference) && `id:${record.id}` === reference)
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
  document.querySelector("#periodFilter").value = period;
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
  const account = accounts.find((item) => item.id === Number(document.querySelector("#accountFilter").value));
  const category = categories.find((item) => item.id === Number(document.querySelector("#categoryFilter").value));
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
  const filterSearch = window.location.search;
  const filterError = restoreTransactionFiltersFromUrl();
  const urlFilters = new URLSearchParams(window.location.search);
  const query = new URLSearchParams();
  const period = document.querySelector("#periodFilter").value;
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
  try {
    if (filterError) throw new Error(filterError);
    const result = await api(`/api/transactions?${query}`);
    if (window.location.search !== filterSearch) return;
    transactions = result.transactions;
    document.querySelector("#transactionExpenseTotal").textContent = dollars(result.summary.expenseCents);
    document.querySelector("#transactionIncomeTotal").textContent = dollars(result.summary.incomeCents);
    document.querySelector("#transactionTransferTotal").textContent = dollars(result.summary.transferPaymentCents);
  } catch (error) {
    if (window.location.search !== filterSearch) return;
    transactions = [];
    document.querySelector("#transactionRows").replaceChildren();
    for (const id of ["#transactionExpenseTotal", "#transactionIncomeTotal", "#transactionTransferTotal"]) document.querySelector(id).textContent = "—";
    document.querySelector("#transactionStatus").textContent = error.message;
    return;
  }
  const body = document.querySelector("#transactionRows");
  body.replaceChildren();
  for (const transaction of transactions) {
    const row = body.insertRow();
    for (const value of [friendlyCalendarDate(transaction.date), transaction.accountName, transaction.description, transaction.categoryName || "—"]) {
      row.insertCell().textContent = value;
    }
    const amountCell = row.insertCell();
    amountCell.className = "amount";
    amountCell.textContent = dollars(transaction.displayAmountCents ?? transaction.amountCents, !transaction.categoryId && !transaction.combinedTransfer);
    const actions = row.insertCell();
    actions.className = "rowActions";
    const duplicateButton = document.createElement("button");
    duplicateButton.type = "button";
    duplicateButton.textContent = "Duplicate";
    const ordinaryEligible = !transaction.transferId && accounts.some((item)=>item.id===transaction.accountId&&item.active) && categories.some((item)=>item.id===transaction.categoryId&&item.active&&!item.hasChildren);
    const transferEligible = Boolean(transaction.transferId);
    duplicateButton.hidden = !ordinaryEligible && !transferEligible;
    duplicateButton.addEventListener("click", () => duplicateTransaction(transaction));
    const simulatorButton = document.createElement("button");
    simulatorButton.type = "button";
    simulatorButton.textContent = "Send to Simulator";
    simulatorButton.hidden = !transaction.simulatorEligible;
    simulatorButton.addEventListener("click", () => openSendToSimulator(transaction));
    const editButton = document.createElement("button");
    editButton.type = "button";
    editButton.textContent = "Edit";
    editButton.addEventListener("click", () => transaction.transferId ? editTransfer(transaction.transferId) : editOrdinaryTransaction(transaction));
    actions.append(simulatorButton, duplicateButton, editButton);
  }
  document.querySelector("#transactionStatus").textContent = `${transactions.length} transaction${transactions.length === 1 ? "" : "s"}`;
  for (const button of document.querySelectorAll("[data-sort]")) {
    const active = button.dataset.sort === query.get("sort");
    button.textContent = button.dataset.sort[0].toUpperCase() + button.dataset.sort.slice(1) + (active ? ` ${query.get("direction") === "asc" ? "▲" : "▼"}` : "");
  }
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
  } catch(error){document.querySelector("#transactionStatus").textContent=error.message;}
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
  } catch (error) { document.querySelector("#transactionStatus").textContent = error.message; }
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

async function applyTransactionFilterForm(event) {
  event.preventDefault();
  window.history.pushState({}, "", ledgerUrl(transactionFilterUrlFromForm()));
  await loadTransactions();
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
  document.querySelector("#transactionAmountHint").textContent = "Enter ordinary expenses and income as positive amounts. Use a negative amount for an Expense refund or an Income reversal.";
  openDialog(document.querySelector("#transactionDialog"), form);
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
  const descriptionInput = document.createElement("input");
  const categorySelect = document.createElement("select"); setMixedCategoryOptions(categorySelect, selectableCategoriesWith(), "Select category");
  const amountInput = document.createElement("input"); amountInput.inputMode = "decimal"; amountInput.placeholder = "0.00";
  for (const control of [dateInput, accountSelect, descriptionInput, categorySelect, amountInput]) row.insertCell().append(control);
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
    const removeButton = document.createElement("button"); removeButton.type = "button"; removeButton.textContent = "Remove";
    removeButton.addEventListener("click", () => row.remove()); actionCell.append(removeButton);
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
  document.querySelector("#transactionAmountHint").textContent = transaction.categoryId ? "Enter ordinary expenses and income as positive amounts. Use a negative amount for an Expense refund or an Income reversal." : "Uncategorized history uses the actual signed ledger amount.";
  openDialog(document.querySelector("#transactionDialog"), form);
}

async function saveTransaction(event) {
  event.preventDefault();
  const form = event.currentTarget;
  if (form.pendingBusy) return;
  if (form.pendingSubmissionBody) {
    showFormError(form, {message: "Check Pending before saving to the ledger."});
    return;
  }
  const transactionId = document.querySelector("#transactionId").value;
  const alsoLogReimbursement = !transactionId && document.querySelector("#alsoLogReimbursement").checked;
  const payload = {date: document.querySelector("#transactionDate").value, accountId: document.querySelector("#transactionAccount").value, description: document.querySelector("#transactionDescription").value, categoryId: document.querySelector("#transactionCategory").value, amount: document.querySelector("#transactionAmount").value, pinned: document.querySelector("#transactionPinned").checked, alsoLogReimbursement};
  if (alsoLogReimbursement) payload.reimbursement = {accountId: document.querySelector("#reimbursementAccount").value, description: document.querySelector("#reimbursementDescription").value, amount: document.querySelector("#reimbursementAmount").value, date: document.querySelector("#reimbursementDate").value};
  const body = JSON.stringify(payload);
  showFormError(form, {message: ""});
  form.pendingBusy = true;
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
    if (transactionId && form.dataset.previousAccountId && Number(form.dataset.previousAccountId) !== Number(payload.accountId)) affectedAccountIds.push(form.dataset.previousAccountId);
    await ledgerNotification(transactionId ? "Saved - Transaction updated" : "Saved - Transaction added", affectedAccountIds);
  }
  if (currentPath === "/new") window.location.assign(ledgerUrl("/"));
  else await refreshAfterSave(refreshDailyPage);
}

async function removeEditedTransaction() {
  const form = document.querySelector("#transactionForm"),
    transactionId = document.querySelector("#transactionId").value;
  if (!transactionId) return;
  const linked = form.dataset.simulatorLinked === "true";
  if (!confirm(`Delete this transaction?${linked?" The linked Simulator row will return to Planned.":""}`)) return;
  const accountId = document.querySelector("#transactionAccount").value;
  try {
    await api(`/api/transactions/${transactionId}`, {
      method: "DELETE"
    });
    document.querySelector("#transactionDialog").close();
    await ledgerNotification("Deleted - Transaction deleted", [accountId]);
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
}

function updateTransferPresentation(updateDescription = true) {
  const destinationSelect = document.querySelector("#transferToAccount");
  const destination = accounts.find((account) => account.id === Number(destinationSelect.value));
  const isPayment = destinationSelect.selectedOptions[0]?.dataset.accountClass === "credit";
  const paymentHint = document.querySelector("#transferPaymentHint");
  for(const [selectId,lineId] of [["#transferFromAccount","#transferFromBalance"],["#transferToAccount","#transferToBalance"]]){const selected=accounts.find((account)=>account.id===Number(document.querySelector(selectId).value));const line=document.querySelector(lineId);line.hidden=!selected||selected.accountClass==="system";if(selected&&selected.accountClass!=="system"){line.textContent=`Current Balance: ${friendlyAccountBalance(selected)}`;}}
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
    const helper = document.createElement("button");
    helper.type = "button";
    helper.className = "transferAmountHelper";
    helper.textContent = result.label;
    helper.setAttribute("aria-label", result.label);
    helper.addEventListener("click", () => document.querySelector("#transferAmount").value = (result.amountCents / 100).toFixed(2));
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
  if (form.pendingBusy) return;
  if (form.pendingSubmissionBody) {
    showFormError(form, {message: "Check Pending before saving to the ledger."});
    return;
  }
  const transferId = document.querySelector("#transferId").value;
  const payload = {date: document.querySelector("#transferDate").value, fromAccountId: document.querySelector("#transferFromAccount").value, toAccountId: document.querySelector("#transferToAccount").value, amount: document.querySelector("#transferAmount").value, description: document.querySelector("#transferDescription").value};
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
  try {
    await api(`/api/transfers/${transferId}`, {
      method: "DELETE"
    });
    document.querySelector("#transferDialog").close();
    await ledgerNotification("Deleted - Transfer deleted", accountIds);
    await refreshAfterSave(refreshDailyPage, "Deleted. Page couldn’t refresh.");
  } catch (error) {
    showFormError(form, error);
  }
}

function applyTransactionTemplate(event) {
  showTransactionCategoryError();
  const template = templates.find((item) => item.id === Number(event.target.value));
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
  const category = categories.find((item) => item.id === Number(document.querySelector("#transactionCategory").value));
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

function percentage(value) {
  return value === null ? "Unavailable" : `${(value / 100).toFixed(2)}%`;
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
  const hideZero = document.querySelector("#hideZeroBalances").checked;
  const cashRows = document.querySelector("#cashAccountRows");
  const creditRows = document.querySelector("#creditAccountRows");
  cashRows.replaceChildren(); creditRows.replaceChildren();
  let cashTotal = 0;
  const orderedAccounts = [...dashboard.accounts].sort((left, right) => Number(left.balanceCents === 0) - Number(right.balanceCents === 0));
  for (const account of orderedAccounts) {
    if (account.accountClass === "cash") {
      cashTotal += account.balanceCents;
      if (hideZero && account.balanceCents === 0 && account.minimumStatus?.state !== "red") continue;
      const row = cashRows.insertRow(); const accountCell=row.insertCell();accountCell.textContent = account.name;if(account.minimumStatus)accountCell.append(" ",statusBadge(account.minimumStatus));
      const balance = row.insertCell(); balance.className = "amount"; balance.textContent = friendlyAccountBalance(account);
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

function renderDashboardExpenseAccounts(dashboard) {
  const body = document.querySelector("#expenseAccountRows"); body.replaceChildren();
  const hideZero = document.querySelector("#hideZeroBalances").checked;
  for (const account of dashboard.accountsByExpense) {
    if (hideZero && account.amountCents === 0) continue;
    const row = body.insertRow(); row.insertCell().textContent = account.name;
    for (const value of [dollars(account.amountCents), percentage(account.percentageHundredths)]) {
      const cell = row.insertCell(); cell.className = "amount"; cell.textContent = value;
    }
  }
}

function renderDashboardExpenseAccountsAndCategories(dashboard) {
  const body = document.querySelector("#expenseAccountCategoryRows"); body.replaceChildren();
  const hideZero = document.querySelector("#hideZeroBalances").checked;
  for (const account of dashboard.expensesByAccountAndCategory) {
    const visibleCategories = account.categories.filter((category) => !hideZero || !category.isZero);
    if (!visibleCategories.length) continue;
    const accountRow = body.insertRow(); accountRow.className = "expenseDetailGroup";
    const accountHeading = document.createElement("th"); accountHeading.scope = "row"; accountHeading.textContent = account.name; accountRow.append(accountHeading);
    const accountAmount = accountRow.insertCell(); accountAmount.className = "amount"; accountAmount.textContent = dollars(account.amountCents);
    for (const category of visibleCategories) {
      const row = body.insertRow(); row.className = "expenseDetailChild";
      row.insertCell().textContent = category.displayName;
      const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(category.amountCents);
    }
  }
}

function renderDashboardExpenseCategoriesAndAccounts(dashboard) {
  const body = document.querySelector("#expenseCategoryAccountRows"); body.replaceChildren();
  const hideZero = document.querySelector("#hideZeroBalances").checked;
  for (const category of dashboard.expensesByCategoryAndAccount) {
    const visibleAccounts = category.accounts.filter((account) => !hideZero || !account.isZero);
    if (!visibleAccounts.length) continue;
    const categoryRow = body.insertRow(); categoryRow.className = "expenseDetailGroup";
    const categoryHeading = document.createElement("th"); categoryHeading.scope = "row"; categoryHeading.textContent = category.displayName; categoryRow.append(categoryHeading);
    const categoryAmount = categoryRow.insertCell(); categoryAmount.className = "amount"; categoryAmount.textContent = dollars(category.amountCents);
    for (const account of visibleAccounts) {
      const row = body.insertRow(); row.className = "expenseDetailChild";
      row.insertCell().textContent = account.name;
      const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(account.amountCents);
    }
  }
}

function renderDashboardIncomeAccounts(dashboard) {
  const body = document.querySelector("#incomeAccountRows"); body.replaceChildren();
  const hideZero = document.querySelector("#hideZeroBalances").checked;
  for (const account of dashboard.accountsByIncome) {
    if (hideZero && account.amountCents === 0) continue;
    const row = body.insertRow(); row.insertCell().textContent = account.name;
    for (const value of [dollars(account.amountCents), percentage(account.percentageHundredths)]) {
      const cell = row.insertCell(); cell.className = "amount"; cell.textContent = value;
    }
  }
}

function renderDashboardNetChangeAccounts(dashboard) {
  const body = document.querySelector("#netChangeAccountRows"); body.replaceChildren();
  const hideZero = document.querySelector("#hideZeroBalances").checked;
  for (const group of dashboard.netChangeGroups) {
    const visibleAccounts = group.accounts.filter((account) => !hideZero || !account.isZero);
    if (!visibleAccounts.length) continue;
    const groupRow = body.insertRow(); groupRow.className = "expenseDetailGroup";
    const groupHeading = document.createElement("th"); groupHeading.scope = "row"; groupHeading.textContent = group.label; groupRow.append(groupHeading);
    const groupAmount = groupRow.insertCell(); groupAmount.className = "amount"; groupAmount.textContent = dollars(group.amountCents);
    for (const account of visibleAccounts) {
      const row = body.insertRow(); row.className = "expenseDetailChild"; row.insertCell().textContent = account.name;
      const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(account.amountCents);
    }
  }
}

function renderDashboardBalanceChangeAccounts(dashboard) {
  const body = document.querySelector("#balanceChangeAccountRows"); body.replaceChildren();
  const hideZero = document.querySelector("#hideZeroBalances").checked;
  for (const group of dashboard.balanceChangeGroups) {
    const visibleAccounts = group.accounts.filter((account) => !hideZero || !account.isZero);
    if (!visibleAccounts.length) continue;
    const groupRow = body.insertRow(); groupRow.className = "expenseDetailGroup";
    const groupHeading = document.createElement("th"); groupHeading.scope = "row"; groupHeading.textContent = group.label; groupRow.append(groupHeading);
    const groupAmount = groupRow.insertCell(); groupAmount.className = "amount"; groupAmount.textContent = dollars(group.amountCents, true);
    for (const account of visibleAccounts) {
      const row = body.insertRow(); row.className = "expenseDetailChild"; row.insertCell().textContent = account.name;
      const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(account.amountCents, true);
    }
  }
}

function showDashboardBreakdown(view) {
  for (const panel of document.querySelectorAll("[data-breakdown-panel]")) {
    panel.hidden = panel.dataset.breakdownPanel !== view;
  }
}

function renderRecentTransactions(rows) {
  document.querySelector("#recentEmptyState").hidden = rows.length > 0;
  document.querySelector("#recentEntryGuidance").hidden = rows.length > 0 || activeAccountsWith().length === 0 || selectableCategoriesWith().length === 0 || browserSession?.role === "auditor";
  const body = document.querySelector("#recentTransactionRows"); body.replaceChildren();
  for (const transaction of rows) {
    const row = body.insertRow();
    for (const value of [friendlyCalendarDate(transaction.date), transaction.accountName, transaction.description, transaction.categoryName || "—"]) row.insertCell().textContent = value;
    const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(transaction.displayAmountCents ?? transaction.amountCents, !transaction.categoryId && !transaction.combinedTransfer);
    const action = row.insertCell(); const edit = document.createElement("button"); edit.type = "button"; edit.textContent = "Edit";
    edit.addEventListener("click", () => transaction.transferId ? editTransfer(transaction.transferId) : editOrdinaryTransaction(transaction));
    action.append(edit);
  }
}

function renderQuickUpdates(rows) {
  const section = document.querySelector("#quickUpdatesSection");
  section.hidden = rows.length === 0;
  const body = document.querySelector("#quickUpdateRows"); body.replaceChildren();
  for (const transaction of rows) {
    const row = body.insertRow();
    for (const value of [friendlyCalendarDate(transaction.date), transaction.accountName, transaction.description, transaction.categoryName || "—"]) row.insertCell().textContent = value;
    const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(transaction.displayAmountCents ?? transaction.amountCents, !transaction.categoryId);
    const action = row.insertCell(); const edit = document.createElement("button"); edit.type = "button"; edit.textContent = "Edit";
    edit.addEventListener("click", () => editOrdinaryTransaction(transaction));
    action.append(edit);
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

function dashboardRefreshLabel(message) {
  const status = document.querySelector("#dashboardRefreshMessage");
  const saved = cachedBalanceSnapshot ? offlineUpdatedLabel(cachedBalanceSnapshot.savedAt).replace(/^Updated/, "Last updated") : "";
  status.textContent = saved ? `${message} \u00b7 ${saved}` : message;
}

function clearCachedDashboardBalances() {
  if (!cachedBalanceSnapshot) return;
  cachedBalanceSnapshot = null;
  document.body.dataset.cachedBalances = "false";
  dashboardRefreshLabel("");
  for (const id of ["cashAccountRows", "creditAccountRows", "cashTotal", "totalCreditBalance", "minimumBalanceAlertLines", "creditUtilizationAlertLines", "totalCreditUtilization"]) document.getElementById(id).replaceChildren();
  for (const id of ["minimumBalanceBanner", "creditUtilizationBanner", "totalCreditUtilizationRow"]) document.getElementById(id).hidden = true;
}

async function showCachedDashboardBalances() {
  if (!browserSession?.userId || !browserSession.ledgerId || !["/", "/new"].includes(currentPath)) return;
  const {userId, ledgerId} = browserSession;
  try {
    const {snapshots} = await OfflineFinance.available(userId);
    if (offlineMode || lastDashboard || browserSession?.userId !== userId || browserSession?.ledgerId !== ledgerId) return;
    const snapshot = snapshots.find((item) => item.userId === userId && item.ledgerId === ledgerId);
    if (!snapshot) return;
    renderDashboardAccounts(snapshot.dashboard);
    cachedBalanceSnapshot = snapshot;
    document.body.dataset.cachedBalances = "true";
    dashboardRefreshLabel("Updating\u2026");
  } catch { /* An unavailable cache never prevents the normal online load. */ }
}

async function loadDashboard(background = false) {
  const requestId = ++dashboardRequestId;
  const selectedQuery = dashboardQuery(), ledgerId = browserSession?.ledgerId;
  dashboardRefreshLabel("Updating…");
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
    const dashboard = await api(`/api/dashboard?${selectedQuery}`, {background: background === true});
    if (requestId !== dashboardRequestId || selectedQuery !== dashboardQuery() || ledgerId !== browserSession?.ledgerId) return;
    renderDashboard(dashboard);
    cachedBalanceSnapshot = null;
    document.body.dataset.cachedBalances = "false";
    dashboardCurrentDate = dashboard.currentDate;
    lastDashboard = dashboard;
    lastDashboardQuery = dashboardQuery();
    await cacheDashboard();
    document.querySelector("#dashboardRefreshMessage").textContent = "";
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

function setDashboardLastYearOption(period, available) {
  const lastYear = period.querySelector('option[value="lastYear"]');
  if (available && !lastYear) {
    period.insertBefore(option(period, "lastYear", "Last Year"), period.querySelector('option[value="last30Days"]'));
  } else if (!available) {
    lastYear?.remove();
  }
}

function renderDashboard(dashboard) {
  const period = document.querySelector("#dashboardPeriod");
  if (period.value === "lastYear" && !dashboard.lastYearAvailable) selectDashboardCustomRange(dashboard);
  setDashboardLastYearOption(period, dashboard.lastYearAvailable);
  if (dashboard.currentDate) {
    const reportingMonth = new Date(`${dashboard.currentDate.slice(0, 7)}-01T00:00:00Z`);
    const monthFormat = {month: "long", timeZone: "UTC"};
    period.querySelector('option[value="thisMonth"]').textContent = `This Month (${reportingMonth.toLocaleDateString("en-US", monthFormat)})`;
    reportingMonth.setUTCMonth(reportingMonth.getUTCMonth() - 1);
    period.querySelector('option[value="lastMonth"]').textContent = `Last Month (${reportingMonth.toLocaleDateString("en-US", monthFormat)})`;
  }
  renderDashboardAccounts(dashboard);
  renderDashboardCategories(dashboard);
  renderDashboardExpenseAccounts(dashboard);
  renderDashboardExpenseAccountsAndCategories(dashboard);
  renderDashboardExpenseCategoriesAndAccounts(dashboard);
  renderDashboardIncomeAccounts(dashboard);
  renderDashboardNetChangeAccounts(dashboard);
  renderDashboardBalanceChangeAccounts(dashboard);
  renderRecentTransactions(dashboard.recentTransactions);
  renderQuickUpdates(dashboard.quickUpdates);
  document.querySelector("#dashboardExpenses").textContent = dollars(dashboard.expensesCents);
  document.querySelector("#dashboardIncome").textContent = dollars(dashboard.incomeCents);
  document.querySelector("#dashboardNet").textContent = dollars(dashboard.netCents);
  document.querySelector("#dashboardSpendingPercentage").textContent = percentage(dashboard.spendingPercentageHundredths);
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

async function initializeDashboardPeriods(background = false, transactionHistory = false) {
  const path = transactionHistory ? "/api/report-periods" : "/api/report-periods?view=dashboard";
  const months = await api(path, {background: background === true});
  const select = document.querySelector(transactionHistory ? "#periodFilter" : "#dashboardPeriod");
  if (!transactionHistory && select.value.startsWith("month:") && !months.includes(select.value.slice(6))) {
    const query = dashboardQuery();
    const range = lastDashboardQuery === query
      ? lastDashboard
      : await api(`/api/dashboard?${query}`, {background: background === true});
    if (dashboardQuery() === query) selectDashboardCustomRange(range);
  }
  const selectedValue = select.value;
  replaceNamedMonthOptions(select, months.map((month) => ({
    value: `month:${month}`,
    label: new Date(`${month}-01T00:00:00`).toLocaleDateString("en-US", {month: "long", year: "numeric"}),
  })));
  if (transactionHistory && selectedValue.startsWith("month:") && !months.includes(selectedValue.slice(6))) {
    option(select, selectedValue, selectedValue.slice(6));
  }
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
    const edit = document.createElement("button"); edit.textContent = "Edit"; edit.addEventListener("click", () => editAccount(account)); actions.append(edit);
  }
  for (const account of accounts.filter((item) => item.accountClass === "credit")) {
    const row = creditBody.insertRow();
    row.insertCell().textContent = account.name + (account.active ? "" : " (archived)");
    row.insertCell().textContent = account.accountSubtype || "—";
    const creditLimit = row.insertCell(); creditLimit.className = "amount"; creditLimit.textContent = account.creditLimitCents === null ? "—" : dollars(account.creditLimitCents);
    const warning = row.insertCell(); warning.className = "amount"; warning.textContent = account.utilizationWarningBasisPoints === null ? "—" : `${Math.floor(account.utilizationWarningBasisPoints / 100)}.${String(account.utilizationWarningBasisPoints % 100).padStart(2, "0")}%`;
    row.insertCell().textContent = account.pinnedForSelection ? "Yes" : "No";
    const actions = row.insertCell(); actions.className = "rowActions";
    const edit = document.createElement("button"); edit.textContent = "Edit"; edit.addEventListener("click", () => editAccount(account)); actions.append(edit);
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
    const account = accounts.find((item) => item.id === Number(id));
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
    const edit = document.createElement("button");
    edit.textContent = "Edit";
    edit.addEventListener("click", () => editCategory(category));
    actions.append(edit);
  }
}
function categoryParents(currentId = null) { return categories.filter((category) => category.parentCategoryId === null && category.id !== Number(currentId)); }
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
  const category = categories.find((item) => item.id === Number(document.querySelector("#categoryId").value));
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
  const body = document.querySelector("#templateRows");
  body.replaceChildren();
  for (const template of templates) {
    const row = body.insertRow();
    row.dataset.templateId = template.id;
    for (const value of [template.displayOrder, template.name + (template.active ? "" : " (archived)"), template.accountName || "—", template.categoryName || "—"]) row.insertCell().textContent = value;
    const amount = row.insertCell();
    amount.className = "amount";
    amount.textContent = template.enteredAmountCents === null ? "—" : dollars(template.enteredAmountCents);
    const actions = row.insertCell();
    actions.className = "rowActions";
    const edit = document.createElement("button");
    edit.textContent = "Edit";
    edit.addEventListener("click", () => editTemplate(template));
    actions.append(edit);
  }
}
function newTemplate() {
  const form = document.querySelector("#templateForm");
  form.reset();
  document.querySelector("#templateId").value = "";
  document.querySelector("#templateDialogTitle").textContent = "New Template";
  document.querySelector("#templateActiveLabel").hidden = true;
  document.querySelector("#deleteTemplateButton").hidden = true;
  setAccountOptions(document.querySelector("#templateAccount"), activeAccountsWith(), "None");
  setMixedCategoryOptions(document.querySelector("#templateCategory"), selectableCategoriesWith(), "None");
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
  document.querySelector("#templateDisplayOrder").value = template.displayOrder;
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
  const id = document.querySelector("#templateId").value;
  const payload = {
    name: document.querySelector("#templateName").value,
    accountId: document.querySelector("#templateAccount").value,
    description: document.querySelector("#templateDescription").value,
    categoryId: document.querySelector("#templateCategory").value,
    amount: document.querySelector("#templateAmount").value,
    prefillAmount: document.querySelector("#templatePrefillAmount").checked,
    displayOrder: document.querySelector("#templateDisplayOrder").value,
    active: document.querySelector("#templateActive").checked
  };
  try {
    await api(id ? `/api/templates/${id}` : "/api/templates", {
      method: id ? "PATCH" : "POST",
      body: JSON.stringify(payload)
    });
    document.querySelector("#templateDialog").close();
    await loadSettings();
  } catch (error) {
    showFormError(form, error);
  }
}
async function removeEditedTemplate() {
  const template = templates.find((item) => item.id === Number(document.querySelector("#templateId").value));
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
  const selected = categories.find((category) => category.id === Number(settings.reimbursementCategoryId));
  document.querySelector("#reimbursementCategoryName").textContent = selected?.name || "Not selected";
  setOptions(document.querySelector("#reimbursementCategorySetting"), categories.filter((category) => category.active && category.reportingRole === "income" && !category.parentCategoryId && !category.hasChildren), "Select category", settings.reimbursementCategoryId);
  document.querySelector("#paychecksPerYear").value = settings.paychecksPerYear || "";
  document.querySelector("#suggestionRounding").value = settings.suggestionRoundingCents ? (Number(settings.suggestionRoundingCents) / 100).toFixed(2) : "";
  document.querySelector("#monthlySuggestionWindow").value = settings.monthlySuggestionWindowDays;
  document.querySelector("#quarterlySuggestionWindow").value = settings.quarterlySuggestionWindowMonths;
  document.querySelector("#annualSuggestionWindow").value = settings.annualSuggestionWindowMonths;
  document.querySelector("#integrationTransferDefaultDescription").checked = settings.integrationTransferDefaultDescription === "1";
  document.querySelector("#themeSetting").value = window.readThemePreference();
  document.querySelector("#databaseTransactionCount").textContent = databaseStatus.transactionCount.toLocaleString("en-US");
  document.querySelector("#databaseAccountCount").textContent = databaseStatus.accountCount.toLocaleString("en-US");
  document.querySelector("#databaseModifiedLocal").textContent = databaseStatus.modifiedLocal;
  rememberLedgerForms();
}

function completeExpenseTemplates() {
  return templates.filter((template) => template.active && template.description
    && template.categoryId && template.enteredAmountCents > 0
    && (!template.accountId || accounts.some((account) => account.id === template.accountId && account.active))
    && categories.some((category) => category.id === template.categoryId && category.active && category.reportingRole === "expense" && !category.hasChildren));
}

async function loadBudget() {
  await loadReferenceData();
  const asOf=document.querySelector("#sinkingFundAsOfDate");if(!asOf.value)asOf.value=today;
  budget = await api(`/api/budget?date=${encodeURIComponent(asOf.value)}`);
  loadedSinkingFundDate=asOf.value;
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
  renderComingUp();
  showBudgetSection();
}

function renderComingUp() {
  const body = document.querySelector("#comingUpRows"); body.replaceChildren();
  for (const item of budget.comingUp) {
    const row = body.insertRow(); row.insertCell().textContent = friendlyCalendarDate(item.date);
    row.insertCell().textContent = item.item; row.insertCell().textContent = item.type;
    const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(item.amountCents);
    const actions = row.insertCell(); actions.className = "rowActions";
    const action = document.createElement("button"); action.type = "button";
    if (item.id.startsWith("payment-")) {
      action.textContent = "+ Transfer";
      const plan = budget.plannedCreditPayments.find((candidate) => candidate.id === Number(item.id.slice(8)));
      action.addEventListener("click", () => makePlannedPayment(plan));
    } else {
      action.textContent = "+ Transaction";
      const planId = Number(item.id.slice(item.id.indexOf("-") + 1));
      const plan = item.id.startsWith("income-")
        ? budget.expectedIncomePlans.find((candidate) => candidate.id === planId)
        : budget.plans.find((candidate) => candidate.id === planId);
      action.addEventListener("click", () => createTransactionFromPlan(plan));
    }
    action.className = "positiveAction";
    actions.append(action);
  }
  document.querySelector("#comingUpEmpty").hidden = budget.comingUp.length !== 0;
}

function showBudgetSection() {
  const sections = {
    "monthly-recurring": "budgetMonthlyRecurring",
    flexible: "budgetFlexible",
    "payments-income": "budgetPaymentsIncome",
    "sinking-funds": "budgetSinkingFunds",
  };
  const selected = sections[location.hash.slice(1)] ? location.hash.slice(1) : "monthly-recurring";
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

function budgetSortState() {
  const urlFilters = new URLSearchParams(window.location.search);
  const validSorts = new Set(["nextDate", "fund", "amount", "setAside", "targetToday"]);
  return {
    sort: validSorts.has(urlFilters.get("sort")) ? urlFilters.get("sort") : "nextDate",
    direction: urlFilters.get("direction") === "desc" ? "desc" : "asc",
  };
}

function renderBudget() {
  const {sort, direction} = budgetSortState();
  const sortValues = {
    nextDate: (plan) => plan.upcomingExpectedDate,
    fund: (plan) => plan.name,
    amount: (plan) => plan.enteredAmountCents,
    setAside: (plan) => plan.monthlyContributionCents,
    targetToday: (plan) => plan.reserveTargetCents,
  };
  const sortedPlans = budget.plans.filter((plan) => plan.frequency !== "monthly").sort((left, right) => {
    const leftValue = sortValues[sort](left);
    const rightValue = sortValues[sort](right);
    if (leftValue === null && rightValue !== null) return 1;
    if (leftValue !== null && rightValue === null) return -1;
    let comparison = typeof leftValue === "number"
      ? leftValue - rightValue
      : String(leftValue ?? "").localeCompare(String(rightValue ?? ""), undefined, {sensitivity: "base"});
    if (comparison === 0) comparison = left.id - right.id;
    return direction === "asc" ? comparison : -comparison;
  });
  const body = document.querySelector("#sinkingFundRows"); body.replaceChildren();
  for (const plan of sortedPlans) {
    const row = body.insertRow();
    if (!plan.active) row.className = "archivedRow";
    const nextDate = row.insertCell(); nextDate.textContent = friendlyCalendarDate(plan.upcomingExpectedDate);
    const frequency = document.createElement("div"); frequency.className = "secondaryText"; frequency.textContent = plan.frequency === "quarterly" ? "Quarterly" : "Yearly"; nextDate.append(frequency);
    row.insertCell().textContent = plan.name + (plan.active ? "" : " (archived)");
    const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(plan.enteredAmountCents);
    const setAside = row.insertCell(); setAside.className = "amount setAsideValues";
    const monthly = document.createElement("div"); monthly.textContent = `Monthly ${dollars(plan.monthlyContributionCents)}`;
    const perPaycheck = document.createElement("div"); perPaycheck.textContent = `Per paycheck ${plan.perPaycheckContributionCents === null ? "—" : dollars(plan.perPaycheckContributionCents)}`;
    setAside.append(monthly, perPaycheck);
    const target = row.insertCell(); target.className = "amount"; target.textContent = dollars(plan.reserveTargetCents);
    appendBudgetPlanActions(row, plan);
  }
  for (const button of document.querySelectorAll("[data-budget-sort]")) {
    button.textContent = button.dataset.label + (button.dataset.budgetSort === sort ? ` ${direction === "asc" ? "▲" : "▼"}` : "");
  }
}

function monthlySortState() {
  const urlFilters = new URLSearchParams(window.location.search);
  const sort = ["nextDate", "expense", "amount"].includes(urlFilters.get("monthlySort")) ? urlFilters.get("monthlySort") : "nextDate";
  return {sort, direction: urlFilters.get("monthlyDirection") === "desc" ? "desc" : "asc"};
}

function renderMonthlyRecurring() {
  const groupBy = document.querySelector("#monthlyRecurringGroupBy").value;
  const {sort, direction} = monthlySortState();
  const sortValues = {
    nextDate: (plan) => plan.upcomingExpectedDate,
    expense: (plan) => plan.name,
    amount: (plan) => plan.enteredAmountCents ?? plan.amountCents,
  };
  const sortMonthlyItems = (items) => [...items].sort((left, right) => {
    const leftValue = sortValues[sort](left);
    const rightValue = sortValues[sort](right);
    let comparison = typeof leftValue === "number"
      ? leftValue - rightValue
      : String(leftValue).localeCompare(String(rightValue), undefined, {sensitivity: "base"});
    if (comparison === 0) comparison = left.id - right.id;
    return direction === "asc" ? comparison : -comparison;
  });
  const appendAggregateRows = (body, groups, labelFor) => {
    body.replaceChildren();
    for (const group of groups) {
      const row = body.insertRow(); row.className = "monthlyRecurringAggregateRow";
      const label = row.insertCell(); label.colSpan = 2; label.textContent = labelFor(group);
      const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(group.amountCents);
      row.insertCell();
      for (const item of sortMonthlyItems(group.items)) {
        const detail = body.insertRow(); detail.className = "monthlyRecurringDetailRow";
        detail.insertCell().textContent = friendlyCalendarDate(item.upcomingExpectedDate);
        detail.insertCell().textContent = item.name;
        const detailAmount = detail.insertCell(); detailAmount.className = "amount"; detailAmount.textContent = dollars(item.amountCents);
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
  const body = document.querySelector("#monthlyRecurringRows"); body.replaceChildren();
  for (const plan of plans) {
    const row = body.insertRow();
    if (!plan.active) row.className = "archivedRow";
    row.insertCell().textContent = friendlyCalendarDate(plan.upcomingExpectedDate);
    const expense = row.insertCell(); expense.textContent = plan.name + (plan.active ? "" : " (archived)");
    const details = [plan.accountName, plan.categoryName].filter(Boolean).join(" · ");
    if (details) { const secondary = document.createElement("div"); secondary.className = "secondaryText"; secondary.textContent = details; expense.append(secondary); }
    const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(plan.enteredAmountCents);
    appendBudgetPlanActions(row, plan);
  }
  for (const button of document.querySelectorAll("[data-monthly-sort]")) {
    button.textContent = button.dataset.label + (button.dataset.monthlySort === sort ? ` ${direction === "asc" ? "▲" : "▼"}` : "");
  }
}

function appendBudgetPlanActions(row, plan) {
  const actions = row.insertCell(); actions.className = "rowActions";
  const create = document.createElement("button"); create.type = "button"; create.className = "positiveAction"; create.textContent = "+ Transaction"; create.disabled = !plan.active; create.addEventListener("click", () => createTransactionFromPlan(plan));
  const edit = document.createElement("button"); edit.type = "button"; edit.textContent = "Edit"; edit.addEventListener("click", () => editSinkingFund(plan));
  actions.append(create, edit);
}

function sortBudget(event) {
  const selectedSort = event.currentTarget.dataset.budgetSort;
  const current = budgetSortState();
  const firstDirection = ["amount", "setAside", "targetToday"].includes(selectedSort) ? "desc" : "asc";
  const direction = current.sort === selectedSort ? current.direction === "asc" ? "desc" : "asc" : firstDirection;
  const urlFilters = new URLSearchParams(window.location.search);
  urlFilters.set("sort", selectedSort); urlFilters.set("direction", direction);
  window.history.pushState({}, "", `/budget?${urlFilters}${window.location.hash}`);
  renderBudget();
}

function sortMonthlyRecurring(event) {
  const selectedSort = event.currentTarget.dataset.monthlySort;
  const current = monthlySortState();
  const firstDirection = selectedSort === "amount" ? "desc" : "asc";
  const direction = current.sort === selectedSort ? current.direction === "asc" ? "desc" : "asc" : firstDirection;
  const urlFilters = new URLSearchParams(window.location.search);
  urlFilters.set("monthlySort", selectedSort); urlFilters.set("monthlyDirection", direction);
  window.history.pushState({}, "", `/budget?${urlFilters}${window.location.hash}`);
  renderMonthlyRecurring();
}

async function createTransactionFromPlan(plan) { await newTransaction(plan.templateId); }

function newSinkingFund() {
  const form = document.querySelector("#sinkingFundForm"); form.reset();
  document.querySelector("#sinkingFundId").value = ""; document.querySelector("#sinkingFundExpectedDate").value = today;
  document.querySelector("#sinkingFundDialogTitle").textContent = "New Budget Plan"; document.querySelector("#sinkingFundActiveLabel").hidden = true;
  document.querySelector("#sinkingFundSubmitButton").textContent = "Create Plan";
  document.querySelector("#deleteSinkingFundButton").hidden = true;
  const usedTemplateIds = new Set(budget.plans.filter((plan) => plan.active).map((plan) => plan.templateId));
  setOptions(document.querySelector("#sinkingFundTemplate"), completeExpenseTemplates().filter((template) => !usedTemplateIds.has(template.id)), "Select template");
  updateRequiredTemplateLink("sinkingFund", false); openDialog(document.querySelector("#sinkingFundDialog"), form);
}

function editSinkingFund(plan) {
  const form = document.querySelector("#sinkingFundForm"); form.reset();
  document.querySelector("#sinkingFundId").value = plan.id; document.querySelector("#sinkingFundFrequency").value = plan.frequency;
  document.querySelector("#sinkingFundExpectedDate").value = plan.expectedDate;
  document.querySelector("#sinkingFundActive").checked = Boolean(plan.active); document.querySelector("#sinkingFundActiveLabel").hidden = false;
  document.querySelector("#deleteSinkingFundButton").hidden = false;
  document.querySelector("#sinkingFundDialogTitle").textContent = "Edit Budget Plan";
  document.querySelector("#sinkingFundSubmitButton").textContent = "Save";
  setOptions(document.querySelector("#sinkingFundTemplate"), completeExpenseTemplates(), "Select template", plan.templateId);
  updateRequiredTemplateLink("sinkingFund", true); openDialog(document.querySelector("#sinkingFundDialog"), form);
}

async function saveSinkingFund(event) {
  event.preventDefault(); const form = event.currentTarget; const id = document.querySelector("#sinkingFundId").value;
  const payload = {templateId: document.querySelector("#sinkingFundTemplate").value, frequency: document.querySelector("#sinkingFundFrequency").value, expectedDate: document.querySelector("#sinkingFundExpectedDate").value, active: document.querySelector("#sinkingFundActive").checked};
  try { await api(id ? `/api/sinking-funds/${id}` : "/api/sinking-funds", {method: id ? "PATCH" : "POST", body: JSON.stringify(payload)}); document.querySelector("#sinkingFundDialog").close(); await loadBudget(); }
  catch (error) { showFormError(form, error); }
}

async function removeEditedSinkingFund() {
  const plan = budget.plans.find((item) => item.id === Number(document.querySelector("#sinkingFundId").value));
  if (!plan || !window.confirm(`Permanently delete Budget plan "${plan.name}"?`)) return;
  try {
    await api(`/api/sinking-funds/${plan.id}`, {
      method: "DELETE"
    });
    document.querySelector("#sinkingFundDialog").close();
    await loadBudget();
  } catch (error) {
    window.alert(error.message);
  }
}

function renderFlexibleBudgets() {
  const body = document.querySelector("#flexibleBudgetRows"); body.replaceChildren();
  for (const item of budget.flexibleBudgets) {
    const row = body.insertRow(); if (!item.active) row.className = "archivedRow";
    row.insertCell().textContent = item.categoryName + (item.active ? "" : " (archived)");
    const target = row.insertCell(); target.className = "amount"; target.textContent = dollars(item.monthlyTargetCents);
    const suggestion = row.insertCell(); suggestion.className = "amount"; suggestion.textContent = dollars(item.suggestionCents);
    const actions = row.insertCell(); const edit = document.createElement("button"); edit.type = "button"; edit.textContent = "Edit"; edit.addEventListener("click", () => editFlexibleBudget(item)); actions.append(edit);
  }
}

function flexibleCategoryOptions(currentId = null) {
  const used = new Set(budget.flexibleBudgets.filter((item) => item.active && item.categoryId !== currentId).map((item) => item.categoryId));
  return budget.flexibleCategories.filter((category) => !used.has(category.id));
}

function updateFlexibleSuggestion() {
  const category = budget.flexibleCategories.find((item) => item.id === Number(document.querySelector("#flexibleBudgetCategory").value));
  document.querySelector("#flexibleBudgetSuggestion").textContent = category ? `Three-month suggestion: ${dollars(category.suggestionCents)}` : "";
}

function newFlexibleBudget() {
  const form = document.querySelector("#flexibleBudgetForm"); form.reset(); document.querySelector("#flexibleBudgetId").value = "";
  document.querySelector("#flexibleBudgetDialogTitle").textContent = "New Category Budget"; document.querySelector("#deleteFlexibleBudgetButton").hidden = true;
  setOptions(document.querySelector("#flexibleBudgetCategory"), flexibleCategoryOptions(), "Select category"); updateFlexibleSuggestion();
  openDialog(document.querySelector("#flexibleBudgetDialog"), form);
}

function editFlexibleBudget(item) {
  const form = document.querySelector("#flexibleBudgetForm"); form.reset(); document.querySelector("#flexibleBudgetId").value = item.id;
  document.querySelector("#flexibleBudgetDialogTitle").textContent = "Edit Category Budget"; document.querySelector("#deleteFlexibleBudgetButton").hidden = false;
  setOptions(document.querySelector("#flexibleBudgetCategory"), flexibleCategoryOptions(item.categoryId), "Select category", item.categoryId);
  document.querySelector("#flexibleBudgetTarget").value = (item.monthlyTargetCents / 100).toFixed(2); updateFlexibleSuggestion(); openDialog(document.querySelector("#flexibleBudgetDialog"), form);
}

async function saveFlexibleBudget(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const id = document.querySelector("#flexibleBudgetId").value;
  const payload = {
    categoryId: document.querySelector("#flexibleBudgetCategory").value,
    monthlyTarget: document.querySelector("#flexibleBudgetTarget").value
  };
  try {
    await api(id ? `/api/flexible-budgets/${id}` : "/api/flexible-budgets", {
      method: id ? "PATCH" : "POST",
      body: JSON.stringify(payload)
    });
    document.querySelector("#flexibleBudgetDialog").close();
    await loadBudget();
  } catch (error) {
    showFormError(form, error);
  }
}
async function removeFlexibleBudget() {
  const item = budget.flexibleBudgets.find((row) => row.id === Number(document.querySelector("#flexibleBudgetId").value));
  if (!item || !window.confirm(`Permanently delete category budget "${item.categoryName}"?`)) return;
  try {
    await api(`/api/flexible-budgets/${item.id}`, {
      method: "DELETE"
    });
    document.querySelector("#flexibleBudgetDialog").close();
    await loadBudget();
  } catch (error) {
    window.alert(error.message);
  }
}

function incomeTemplates() {
  return templates.filter((template) => template.active && template.description && template.categoryId && template.enteredAmountCents > 0 && (!template.accountId || accounts.some((account) => account.id === template.accountId && account.active)) && categories.some((category) => category.id === template.categoryId && category.active && category.reportingRole === "income" && !category.hasChildren));
}

function nextDateSort(items, state, values) {
  return [...items].sort((left, right) => {
    const leftValue = values[state.sort](left);
    const rightValue = values[state.sort](right);
    let comparison = typeof leftValue === "number" ? leftValue - rightValue : String(leftValue).localeCompare(String(rightValue), undefined, {
      sensitivity: "base"
    });
    if (comparison === 0) comparison = left.id - right.id;
    return state.direction === "asc" ? comparison : -comparison;
  });
}
function planSortState(prefix, validSorts) {
  const values = new URLSearchParams(window.location.search);
  const sort = validSorts.includes(values.get(`${prefix}Sort`)) ? values.get(`${prefix}Sort`) : "nextDate";
  return {
    sort,
    direction: values.get(`${prefix}Direction`) === "desc" ? "desc" : "asc"
  };
}
function changePlanSort(prefix, selectedSort, numeric, render) {
  const current = planSortState(prefix, prefix === "income" ? ["nextDate", "income", "amount"] : ["nextDate", "account", "description", "amount"]);
  const first = numeric.includes(selectedSort) ? "desc" : "asc";
  const direction = current.sort === selectedSort ? current.direction === "asc" ? "desc" : "asc" : first;
  const values = new URLSearchParams(window.location.search);
  values.set(`${prefix}Sort`, selectedSort);
  values.set(`${prefix}Direction`, direction);
  window.history.pushState({}, "", `/budget?${values}${window.location.hash}`);
  render();
}

function renderExpectedIncome() {
  const state = planSortState("income", ["nextDate", "income", "amount"]); const values = {nextDate: (item) => item.upcomingExpectedDate, income: (item) => item.name, amount: (item) => item.enteredAmountCents};
  const body = document.querySelector("#expectedIncomeRows"); body.replaceChildren();
  for (const item of nextDateSort(budget.expectedIncomePlans, state, values)) { const row = body.insertRow(); if (!item.active) row.className = "archivedRow"; row.insertCell().textContent = friendlyCalendarDate(item.upcomingExpectedDate); const income = row.insertCell(); income.textContent = item.name + (item.active ? "" : " (archived)"); const details = [item.accountName, item.categoryName].filter(Boolean).join(" · "); if (details) { const secondary = document.createElement("div"); secondary.className = "secondaryText"; secondary.textContent = details; income.append(secondary); } const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(item.enteredAmountCents); const actions = row.insertCell(); const create = document.createElement("button"); create.type = "button"; create.className = "positiveAction"; create.textContent = "+ Transaction"; create.disabled = !item.active; create.addEventListener("click", () => createTransactionFromPlan(item)); const edit = document.createElement("button"); edit.type = "button"; edit.textContent = "Edit"; edit.addEventListener("click", () => editExpectedIncome(item)); actions.append(create, edit); }
  for (const button of document.querySelectorAll("[data-income-sort]")) button.textContent = button.dataset.label + (button.dataset.incomeSort === state.sort ? ` ${state.direction === "asc" ? "▲" : "▼"}` : "");
}

function newExpectedIncome() {
  const form = document.querySelector("#expectedIncomeForm");
  form.reset();
  document.querySelector("#expectedIncomeId").value = "";
  document.querySelector("#expectedIncomeDate").value = today;
  document.querySelector("#expectedIncomeDialogTitle").textContent = "New Expected Monthly Income";
  document.querySelector("#expectedIncomeActiveLabel").hidden = true;
  document.querySelector("#deleteExpectedIncomeButton").hidden = true;
  setOptions(document.querySelector("#expectedIncomeTemplate"), incomeTemplates(), "Select template");
  updateRequiredTemplateLink("expectedIncome", false);
  openDialog(document.querySelector("#expectedIncomeDialog"), form);
}
function editExpectedIncome(item) {
  const form = document.querySelector("#expectedIncomeForm");
  form.reset();
  document.querySelector("#expectedIncomeId").value = item.id;
  document.querySelector("#expectedIncomeDate").value = item.expectedDate;
  document.querySelector("#expectedIncomeActive").checked = Boolean(item.active);
  document.querySelector("#expectedIncomeActiveLabel").hidden = false;
  document.querySelector("#deleteExpectedIncomeButton").hidden = false;
  document.querySelector("#expectedIncomeDialogTitle").textContent = "Edit Expected Income";
  setOptions(document.querySelector("#expectedIncomeTemplate"), incomeTemplates(), "Select template", item.templateId);
  updateRequiredTemplateLink("expectedIncome", true);
  openDialog(document.querySelector("#expectedIncomeDialog"), form);
}
async function saveExpectedIncome(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const id = document.querySelector("#expectedIncomeId").value;
  const payload = {
    templateId: document.querySelector("#expectedIncomeTemplate").value,
    expectedDate: document.querySelector("#expectedIncomeDate").value,
    active: document.querySelector("#expectedIncomeActive").checked
  };
  try {
    await api(id ? `/api/expected-income-plans/${id}` : "/api/expected-income-plans", {
      method: id ? "PATCH" : "POST",
      body: JSON.stringify(payload)
    });
    document.querySelector("#expectedIncomeDialog").close();
    await loadBudget();
  } catch (error) {
    showFormError(form, error);
  }
}
async function removeExpectedIncome() {
  const item = budget.expectedIncomePlans.find((row) => row.id === Number(document.querySelector("#expectedIncomeId").value));
  if (!item || !window.confirm(`Permanently delete expected income "${item.name}"?`)) return;
  try {
    await api(`/api/expected-income-plans/${item.id}`, {
      method: "DELETE"
    });
    document.querySelector("#expectedIncomeDialog").close();
    await loadBudget();
  } catch (error) {
    window.alert(error.message);
  }
}

function renderPlannedPayments() {
  const state = planSortState("payment", ["nextDate", "account", "description", "amount"]); const values = {nextDate: (item) => item.upcomingExpectedDate, account: (item) => item.accountName, description: (item) => item.description, amount: (item) => item.amountCents}; const body = document.querySelector("#plannedPaymentRows"); body.replaceChildren();
  for (const item of nextDateSort(budget.plannedCreditPayments, state, values)) { const row = body.insertRow(); if (!item.active) row.className = "archivedRow"; row.insertCell().textContent = friendlyCalendarDate(item.upcomingExpectedDate); const payment = row.insertCell(); payment.textContent = item.description; const account = document.createElement("div"); account.className = "secondaryText"; account.textContent = item.accountName + (item.active ? "" : " (archived)"); payment.append(account); const amount = row.insertCell(); amount.className = "amount"; amount.textContent = dollars(item.amountCents); const actions = row.insertCell(); const make = document.createElement("button"); make.type = "button"; make.className = "positiveAction"; make.textContent = "+ Transfer"; make.disabled = !item.active; make.addEventListener("click", () => makePlannedPayment(item)); const edit = document.createElement("button"); edit.type = "button"; edit.textContent = "Edit"; edit.addEventListener("click", () => editPlannedPayment(item)); actions.append(make, edit); }
  for (const button of document.querySelectorAll("[data-payment-sort]")) button.textContent = button.dataset.label + (button.dataset.paymentSort === state.sort ? ` ${state.direction === "asc" ? "▲" : "▼"}` : "");
}

function creditPaymentAccounts() { return accounts.filter((account) => account.active && account.accountClass === "credit" && ["Credit Card", "Personal Loan"].includes(account.accountSubtype)); }
function newPlannedPayment() {
  const form = document.querySelector("#plannedPaymentForm");
  form.reset();
  document.querySelector("#plannedPaymentId").value = "";
  document.querySelector("#plannedPaymentDate").value = today;
  document.querySelector("#plannedPaymentDialogTitle").textContent = "New Planned Monthly Debt Payment";
  document.querySelector("#plannedPaymentActiveLabel").hidden = true;
  document.querySelector("#deletePlannedPaymentButton").hidden = true;
  setAccountOptions(document.querySelector("#plannedPaymentAccount"), creditPaymentAccounts(), "Select account");
  openDialog(document.querySelector("#plannedPaymentDialog"), form);
}
function editPlannedPayment(item) {
  const form = document.querySelector("#plannedPaymentForm");
  form.reset();
  document.querySelector("#plannedPaymentId").value = item.id;
  document.querySelector("#plannedPaymentDate").value = item.expectedDate;
  setAccountOptions(document.querySelector("#plannedPaymentAccount"), creditPaymentAccounts(), "Select account", item.accountId);
  document.querySelector("#plannedPaymentDescription").value = item.description;
  document.querySelector("#plannedPaymentAmount").value = (item.amountCents / 100).toFixed(2);
  document.querySelector("#plannedPaymentActive").checked = Boolean(item.active);
  document.querySelector("#plannedPaymentActiveLabel").hidden = false;
  document.querySelector("#deletePlannedPaymentButton").hidden = false;
  document.querySelector("#plannedPaymentDialogTitle").textContent = "Edit Planned Monthly Debt Payment";
  openDialog(document.querySelector("#plannedPaymentDialog"), form);
}
async function savePlannedPayment(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const id = document.querySelector("#plannedPaymentId").value;
  const payload = {
    expectedDate: document.querySelector("#plannedPaymentDate").value,
    accountId: document.querySelector("#plannedPaymentAccount").value,
    description: document.querySelector("#plannedPaymentDescription").value,
    amount: document.querySelector("#plannedPaymentAmount").value,
    active: document.querySelector("#plannedPaymentActive").checked
  };
  try {
    await api(id ? `/api/planned-credit-payments/${id}` : "/api/planned-credit-payments", {
      method: id ? "PATCH" : "POST",
      body: JSON.stringify(payload)
    });
    document.querySelector("#plannedPaymentDialog").close();
    await loadBudget();
  } catch (error) {
    showFormError(form, error);
  }
}
async function removePlannedPayment() {
  const item = budget.plannedCreditPayments.find((row) => row.id === Number(document.querySelector("#plannedPaymentId").value));
  if (!item || !window.confirm(`Permanently delete planned payment "${item.description}"?`)) return;
  try {
    await api(`/api/planned-credit-payments/${item.id}`, {
      method: "DELETE"
    });
    document.querySelector("#plannedPaymentDialog").close();
    await loadBudget();
  } catch (error) {
    window.alert(error.message);
  }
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
      row.insertCell().textContent = session.client + (session.current ? " — This session" : "");
      row.insertCell().textContent = session.lastIp || "Unknown";
      row.insertCell().textContent = accountSessionTime(session.signedInAt);
      row.insertCell().textContent = accountSessionTime(session.lastActiveAt);
      const button = document.createElement("button");
      button.type = "button"; button.dataset.viewControl = "true"; button.textContent = "Log out"; button.className = "destructiveButton";
      button.addEventListener("click", () => logoutAccountSessions({id: session.id}, button, session));
      row.insertCell().append(button);
    }
    document.querySelector("#logoutOtherSessions").disabled = !sessions.some((session) => !session.current);
  } catch (error) { if (requestSequence === accountSessionsRequestSequence) errorMessage.textContent = error.message; }
}

async function logoutAccountSessions(selection, button, session) {
  const target = selection.others ? "all your other sessions" : session?.current ? "this session" : `the session for "${session?.client || "Unknown client"}"`;
  if (!confirm(`Log out ${target}? Associated notification enrollments will also be removed. You will need to sign in again on the affected sessions.`)) return;
  accountSessionsRequestSequence += 1;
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
let notificationLabelStatusTimer = null;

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
      const client = row.insertCell();
      client.textContent = (enrollment.label || enrollment.client) + (enrollment.current ? " — This device" : "");
      if (enrollment.label) {
        const browser = document.createElement("div"); browser.className = "secondaryText"; browser.textContent = enrollment.client; client.append(browser);
      }
      row.insertCell().textContent = enrollment.ledgerName;
      row.insertCell().textContent = {"signed-in": "Signed in", "no-active-session": "No active session"}[enrollment.sessionStatus] || "Unknown";
      const button = document.createElement("button");
      button.type = "button"; button.dataset.viewControl = "true"; button.textContent = "Disable notifications"; button.className = "destructiveButton";
      button.addEventListener("click", () => disableAccountNotifications({id: enrollment.id}, button, enrollment));
      const actions = row.insertCell();
      actions.append(button);
      const edit = document.createElement("button"); edit.type = "button"; edit.dataset.viewControl = "true"; edit.textContent = "Edit Label";
      edit.addEventListener("click", () => openNotificationLabelDialog(enrollment));
      actions.append(" ", edit);
    }
    document.querySelector("#disableAllAccountNotifications").disabled = enrollments.length === 0;
  } catch (error) { if (requestSequence === accountNotificationsRequestSequence) errorMessage.textContent = error.message; }
}

function openNotificationLabelDialog(enrollment) {
  const form = document.querySelector("#notificationLabelForm");
  form.reset();
  form.enrollmentId = enrollment.id;
  document.querySelector("#notificationDeviceLabel").value = enrollment.label || "";
  openDialog(document.querySelector("#notificationLabelDialog"), form);
}

async function saveNotificationLabel(event) {
  event.preventDefault();
  clearTimeout(notificationLabelStatusTimer);
  document.querySelector("#accountNotificationsStatus").textContent = "";
  const form = event.currentTarget, button = form.querySelector("button[type='submit']");
  button.disabled = true;
  try {
    await api("/api/account/notifications/label", {method: "POST", body: JSON.stringify({id: form.enrollmentId, label: document.querySelector("#notificationDeviceLabel").value})});
    document.querySelector("#notificationLabelDialog").close();
    await loadAccountNotifications();
    const status = document.querySelector("#accountNotificationsStatus");
    status.textContent = "Device label saved.";
    notificationLabelStatusTimer = setTimeout(() => {
      if (status.textContent === "Device label saved.") status.textContent = "";
    }, 5000);
  } catch (error) { showFormError(form, error); }
  finally { button.disabled = false; }
}

async function disableAccountNotifications(selection, button, enrollment) {
  const target = selection.all ? "all your devices across all ledgers" : `"${enrollment?.label || enrollment?.client || "this device"}" in "${enrollment?.ledgerName || "this ledger"}"`;
  if (!confirm(`Disable notifications for ${target}? Re-enabling requires explicit action on each affected device. Already delivered notifications and browser permission will remain.`)) return;
  accountNotificationsRequestSequence += 1;
  clearTimeout(notificationLabelStatusTimer);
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

async function start() {
  await OfflineFinance.ready;
  browserSession = await api("/api/session");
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
  for (const link of document.querySelectorAll("header a")) if (link.getAttribute("href") === (path === "/new" ? "/" : path)) link.setAttribute("aria-current", "page");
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
  await showCachedDashboardBalances();
  await initializeLedgerNavigation();
  await loadRecipientInvitations();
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
  if (path === "/" || path === "/new") { await loadReferenceData(); await initializeDashboardPeriods(); await loadDashboard(); }
  applicationWorker();
  if (path === "/settings") { await refreshPushSettings(); await refreshOnlineCacheStatus(); }
  lifecycleReady = true;
  scheduleVisibleCheck();
  if (path === "/new" && ["owner", "member"].includes(browserSession.role)) {
    const transactionDialog = document.querySelector("#transactionDialog");
    transactionDialog.addEventListener("close", () => { if (window.location.pathname === "/new") window.history.replaceState({}, "", ledgerUrl("/")); }, {once: true});
    await newTransaction();
  }
}

document.querySelector("#newTransactionButton").addEventListener("click", () => newTransaction()); document.querySelector("#newTransferButton").addEventListener("click", newTransfer); document.querySelector("#transactionForm").addEventListener("submit", saveTransaction); document.querySelector("#transferForm").addEventListener("submit", saveTransfer);
document.querySelector("#sendToSimulatorForm").addEventListener("submit", sendToSimulator);
document.querySelector("#transactionDate").addEventListener("change", () => { if (!document.querySelector("#transactionId").value) refreshTemplateSuggestions(); });
document.querySelector("#showAllTemplates").addEventListener("change", () => refreshTemplateSuggestions());
document.querySelector("#newBulkEntryButton").addEventListener("click", newBulkEntry); document.querySelector("#dashboardBulkEntryButton").addEventListener("click", newBulkEntry); document.querySelector("#bulkEntryForm").addEventListener("submit", saveBulkEntry);
document.querySelector("#transferToAccount").addEventListener("change", () => updateTransferPresentation(true));
document.querySelector("#transferFromAccount").addEventListener("change", () => updateTransferPresentation(false));
document.querySelector("#filterForm").addEventListener("submit", applyTransactionFilterForm); document.querySelector("#periodFilter").addEventListener("change", (event) => { const custom = event.target.value === "custom"; document.querySelector("#transactionCustomDates").hidden = !custom; document.querySelector("#startDateFilter").disabled = !custom; document.querySelector("#endDateFilter").disabled = !custom; });
document.querySelector("#amountModeFilter").addEventListener("change", updateAmountFilterPresentation);
for (const button of document.querySelectorAll("[data-sort]")) button.addEventListener("click", sortTransactions);
for (const button of document.querySelectorAll("[data-budget-sort]")) button.addEventListener("click", sortBudget);
for (const button of document.querySelectorAll("[data-monthly-sort]")) button.addEventListener("click", sortMonthlyRecurring);
for (const button of document.querySelectorAll("[data-income-sort]")) button.addEventListener("click", (event) => changePlanSort("income", event.currentTarget.dataset.incomeSort, ["amount"], renderExpectedIncome));
for (const button of document.querySelectorAll("[data-payment-sort]")) button.addEventListener("click", (event) => changePlanSort("payment", event.currentTarget.dataset.paymentSort, ["amount"], renderPlannedPayments));
document.querySelector("#newAccountButton").addEventListener("click", newAccount); document.querySelector("#accountForm").addEventListener("submit", saveAccount);document.querySelector("#reconcileAccountButton").addEventListener("click",saveReconciliation); document.querySelector("#newCategoryButton").addEventListener("click", newCategory); document.querySelector("#categoryForm").addEventListener("submit", saveCategory); document.querySelector("#accountClass").addEventListener("change", () => updateAccountSubtypeOptions()); document.querySelector("#accountSubtype").addEventListener("change", updateCreditLimitVisibility);
document.querySelector("#newTemplateButton").addEventListener("click", newTemplate); document.querySelector("#templateForm").addEventListener("submit", saveTemplate); document.querySelector("#transactionTemplate").addEventListener("change", applyTransactionTemplate);
document.querySelector("#deleteCategoryButton").addEventListener("click", removeEditedCategory);
document.querySelector("#deleteTemplateButton").addEventListener("click", removeEditedTemplate);
document.querySelector("#releaseHistoryButton").addEventListener("click", () => document.querySelector("#releaseHistoryDialog").showModal());
document.querySelector("#changeReimbursementCategoryButton").addEventListener("click", changeReimbursementCategory);
document.querySelector("#reimbursementCategoryForm").addEventListener("submit", saveReimbursementCategory);
document.querySelector("#newSinkingFundButton").addEventListener("click", newSinkingFund);
document.querySelector("#monthlyRecurringGroupBy").addEventListener("change", renderMonthlyRecurring);
document.querySelector("#sinkingFundForm").addEventListener("submit", saveSinkingFund);
document.querySelector("#deleteSinkingFundButton").addEventListener("click", removeEditedSinkingFund);
document.querySelector("#newFlexibleBudgetButton").addEventListener("click", newFlexibleBudget);
document.querySelector("#flexibleBudgetCategory").addEventListener("change", updateFlexibleSuggestion);
document.querySelector("#flexibleBudgetForm").addEventListener("submit", saveFlexibleBudget);
document.querySelector("#deleteFlexibleBudgetButton").addEventListener("click", removeFlexibleBudget);
document.querySelector("#newExpectedIncomeButton").addEventListener("click", newExpectedIncome);
document.querySelector("#expectedIncomeForm").addEventListener("submit", saveExpectedIncome);
document.querySelector("#deleteExpectedIncomeButton").addEventListener("click", removeExpectedIncome);
document.querySelector("#newPlannedPaymentButton").addEventListener("click", newPlannedPayment);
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
document.querySelector("#notificationLabelForm").addEventListener("submit", saveNotificationLabel);
document.querySelector("#changeAccountNameButton").addEventListener("click", openAccountNameDialog);
document.querySelector("#changeAccountPasswordButton").addEventListener("click", openAccountPasswordDialog);
document.querySelector("#accountPasswordDialog").addEventListener("close", () => document.querySelector("#accountPasswordForm").reset());
document.querySelector("#accountNameForm").addEventListener("submit", saveAccountName);
document.querySelector("#accountPasswordForm").addEventListener("submit", changeAccountPassword);
document.querySelector(".settingsNavigation").addEventListener("click", useSettingsFragmentNavigation);
document.querySelector(".budgetNavigation").addEventListener("click", useBudgetFragmentNavigation);
const transactionCategory = document.querySelector("#transactionCategory");
transactionCategory.addEventListener("invalid", () => showTransactionCategoryError("Choose a category."));
transactionCategory.addEventListener("change", () => {
  showTransactionCategoryError();
  updateReimbursementAvailability();
});
document.querySelector("#alsoLogReimbursement").addEventListener("change", updateReimbursementFields);
document.querySelector("#dashboardTransactionButton").addEventListener("click", () => newTransaction()); document.querySelector("#dashboardTransferButton").addEventListener("click", newTransfer); document.querySelector("#hideZeroBalances").addEventListener("change", loadDashboard); document.querySelector("#dashboardPeriod").addEventListener("change", () => { if (!updateDashboardCustomDates()) loadDashboard(); }); document.querySelector("#dashboardStartDate").addEventListener("change", () => { if (document.querySelector("#dashboardEndDate").value) loadDashboard(); }); document.querySelector("#dashboardEndDate").addEventListener("change", () => { if (document.querySelector("#dashboardStartDate").value) loadDashboard(); });
document.querySelector("#dashboardBreakdown").addEventListener("change", (event) => { showDashboardBreakdown(event.target.value); cacheDashboard(); });
document.querySelector("#newSimulatorPlanButton").addEventListener("click",()=>openSimulatorPlanDialog("new"));
document.querySelector("#emptyNewSimulatorPlanButton").addEventListener("click",()=>openSimulatorPlanDialog("new"));
document.querySelector("#duplicateSimulatorPlanButton").addEventListener("click",()=>openSimulatorPlanDialog("duplicate"));
document.querySelector("#editSimulatorPlanButton").addEventListener("click",()=>openSimulatorPlanDialog("edit"));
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
  document.querySelector("#releaseHistoryButton").dataset.viewControl = "true";
  document.querySelector("#filterForm button[type='submit']").dataset.viewControl = "true";
  for (const control of document.querySelectorAll("#settingsPage input, #settingsPage select, dialog input, dialog select")) {
    if (!control.closest("#settingsMyAccount, [data-account-dialog]") && !["themeSetting", "auditPerPage"].includes(control.id)) control.disabled = true;
  }
  for (const button of document.querySelectorAll("#releaseHistoryDialog [data-close]")) button.dataset.viewControl = "true";
}

function renderAuditorWorksheet() {
  const body = document.querySelector("#simulatorRows");
  body.replaceChildren();
  for (const savedRow of simulator.plan.rows) {
    const row = body.insertRow();
    const accountName = (id) => accounts.find((account) => account.id === id)?.name || "—";
    const accountNames = savedRow.fromAccountId && savedRow.toAccountId ? `${accountName(savedRow.fromAccountId)} → ${accountName(savedRow.toAccountId)}` : accountName(savedRow.fromAccountId || savedRow.toAccountId);
    for (const value of [savedRow.rowType + (savedRow.executed ? " (Executed)" : ""), "—", accountNames, savedRow.label || "—", dollars(savedRow.effectiveAmountCents ?? savedRow.amountCents ?? 0), "—"]) row.insertCell().textContent = value;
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
    const reveal = document.createElement("button"); reveal.type = "button"; reveal.textContent = "Reveal";
    reveal.addEventListener("click", async () => {
      try {
        if (reveal.textContent === "Hide") { value.textContent = "••••••••"; reveal.textContent = "Reveal"; }
        else { value.textContent = (await api(`/api/integration-secrets/${secret.id}/reveal`, {method: "POST"})).secret; reveal.textContent = "Hide"; }
      } catch (error) { document.querySelector("#integrationSecretStatus").textContent = error.message; }
    });
    const copy = document.createElement("button"); copy.type = "button"; copy.textContent = "Copy";
    copy.addEventListener("click", async () => {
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
    const editLabel = document.createElement("button"); editLabel.type = "button"; editLabel.textContent = "Edit Label";
    editLabel.addEventListener("click", async () => {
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
      const toggle = document.createElement("button"); toggle.type = "button"; toggle.textContent = secret.active ? "Disable" : "Enable";
      toggle.addEventListener("click", async () => {
        toggle.disabled = true;
        try {
          await api(`/api/integration-secrets/${secret.id}/state`, {method: "POST", body: JSON.stringify({enabled: !secret.active})});
          await loadIntegrationSecrets();
        } catch (error) { document.querySelector("#integrationSecretStatus").textContent = error.message; toggle.disabled = false; }
      });
      actions.append(" ", toggle);
      const revoke = document.createElement("button"); revoke.type = "button"; revoke.textContent = "Revoke";
      revoke.addEventListener("click", async () => {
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
    if (pendingLatestId === null) {
      try { const saved = sessionStorage.getItem(storageKey); if (saved !== null) pendingLatestId = Number(saved); } catch {}
    }
    const hasNew = pendingLatestId !== null && result.ids.some((id) => id > pendingLatestId);
    pendingLatestId = Math.max(pendingLatestId || 0, result.latestId);
    try { sessionStorage.setItem(storageKey, String(pendingLatestId)); } catch {}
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
  try { await refreshPendingCount(); } catch { /* Keep the last confirmed count until the next check. */ }
  if (["/", "/new"].includes(currentPath)) {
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
document.querySelector("#dashboardReviewPendingButton").addEventListener("click", () => location.assign(ledgerUrl("/pending")));
document.querySelector("#pendingNotificationAction").addEventListener("click", async () => {
  if (currentPath !== "/pending") { closeNotification(); location.assign(ledgerUrl("/pending")); return; }
  if (document.querySelector("#pendingForm .unsavedRow") && !confirm("Discard unsaved Pending edits and refresh?")) return;
  if (pendingDecisionBusy || pendingReviewElements().some((row) => row.saving)) return;
  try { await loadReferenceData(); await loadPendingReview(); closeNotification(); }
  catch (error) { sendNotification(error.message, {pending: true, color: "yellow"}); }
});

function pendingDraft(row) {
  const fields = row.dataset.kind === "transfer" ? ["date", "fromAccountId", "toAccountId", "description", "amount"] : ["date", "accountId", "description", "categoryId", "amount"];
  const draft = {id: Number(row.dataset.id)};
  for (const name of fields) {
    const value = row.querySelector(`[data-pending-field="${name}"]`).value;
    draft[name] = name.endsWith("Id") ? Number(value) || null : value;
  }
  return draft;
}

function pendingReviewElements() {
  return [...document.querySelectorAll("#pendingRows tr, #pendingTransferRows tr")];
}

async function refreshPendingSummary() {
  await Promise.all([refreshPendingSummaryGroup(false), refreshPendingSummaryGroup(true)]);
}

async function refreshPendingSummaryGroup(selectedOnly) {
  const state = pendingSummaryState[selectedOnly ? "selected" : "all"];
  const rows = pendingReviewElements()
    .filter((row) => !selectedOnly || row.querySelector("[data-pending-selected]").checked)
    .map((row) => ({kind: row.dataset.kind, amount: row.querySelector("[data-pending-field=amount]").value}));
  const signature = JSON.stringify(rows);
  if (signature === state.signature) return;
  state.signature = signature;
  const requestId = ++state.requestId;
  const transactionTotal = document.querySelector(selectedOnly ? "#pendingSelectedTransactionTotal" : "#pendingTransactionTotal");
  const transferTotal = document.querySelector(selectedOnly ? "#pendingSelectedTransferTotal" : "#pendingTransferTotal");
  const status = document.querySelector(selectedOnly ? "#pendingSelectedSummaryStatus" : "#pendingSummaryStatus");
  if (selectedOnly && !rows.length) {
    transactionTotal.textContent = "$0.00"; transferTotal.textContent = "$0.00";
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
  row.querySelector("[data-pending-save]").hidden = !dirty;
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
  status.hidden = false;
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
  } finally {
    row.saving = false;
    controls.forEach((control) => { control.disabled = false; });
    if (row.previewError?.field) row.querySelector(`[data-pending-field="${row.previewError.field}"]`)?.focus();
    updatePendingRowActions(row);
  }
}

function pendingTransferDefaultDescription(row) {
  const destination = accounts.find((account) => account.id === Number(row.querySelector("[data-pending-field=toAccountId]").value));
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
  updatePendingRowActions(row);
  previewPendingRow(row);
}

async function previewPendingRow(row, refreshSummary = true) {
  if (refreshSummary) refreshPendingSummary();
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

async function loadPendingReview() {
  for (const state of Object.values(pendingSummaryState)) { ++state.requestId; state.signature = null; }
  document.querySelector("#pendingSelectedTransactionTotal").textContent = "$0.00";
  document.querySelector("#pendingSelectedTransferTotal").textContent = "$0.00";
  document.querySelector("#pendingSelectedSummaryStatus").textContent = "";
  document.querySelector("#pendingSummaryStatus").textContent = "";
  const review = await api("/api/pending");
  document.querySelector("#refreshPendingButton").hidden = true;
  const transactionBody = document.querySelector("#pendingRows"), transferBody = document.querySelector("#pendingTransferRows");
  transactionBody.replaceChildren(); transferBody.replaceChildren();
  document.querySelector("#pendingTransactionsHeading").textContent = `Transactions (${review.transactionCount})`;
  document.querySelector("#pendingTransfersHeading").textContent = `Transfers (${review.transferCount})`;
  document.querySelector("#pendingEmpty").hidden = Boolean(review.count);
  document.querySelector("#approvePendingButton").hidden = !review.count;
  document.querySelector("#approveAllPendingButton").hidden = !review.count;
  document.querySelector("#rejectPendingButton").hidden = !review.count;
  const previews = [];
  for (const proposal of review.rows) {
    const body = proposal.kind === "transfer" ? transferBody : transactionBody;
    const row = body.insertRow(); row.dataset.kind = proposal.kind; row.dataset.id = proposal.id; row.dataset.originalRole = proposal.originalRole; row.reviewVersion = proposal.reviewVersion;
    const selected = document.createElement("input"); selected.type = "checkbox"; selected.setAttribute("aria-label", `Select proposal ${proposal.id} from ${proposal.label}`); selected.dataset.pendingSelected = "true"; row.insertCell().append(selected);
    selected.addEventListener("change", () => refreshPendingSummary());
    row.insertCell().textContent = proposal.label;
    for (const [name, label] of (proposal.kind === "transfer" ? [["date", "Date"], ["fromAccountId", "From Account"], ["toAccountId", "To Account"], ["description", "Description"], ["amount", "Positive USD Amount"]] : [["date", "Date"], ["accountId", "Account"], ["description", "Description"], ["categoryId", "Category"], ["amount", "Entered USD Amount"]])) {
      const control = document.createElement(["accountId", "categoryId", "fromAccountId", "toAccountId"].includes(name) ? "select" : "input");
      control.dataset.pendingField = name; control.setAttribute("aria-label", `${label} for proposal ${proposal.id}`);
      if (["fromAccountId", "toAccountId"].includes(name)) setAccountOptions(control, transferAccountsWith(proposal[name]), "Select account", proposal[name]);
      else if (name === "accountId") setAccountOptions(control, activeAccountsWith(proposal.accountId), "Select account", proposal.accountId);
      else if (name === "categoryId") setMixedCategoryOptions(control, categories.filter((category) => category.active && !category.hasChildren || category.id === proposal.categoryId), "Select category", proposal.categoryId);
      else { control.type = name === "date" ? "date" : "text"; control.value = proposal[name]; if (name === "amount") { control.inputMode = "decimal"; control.dataset.money = "true"; } }
      if (control.tagName === "SELECT" && proposal[name] && control.value !== String(proposal[name])) { option(control, proposal[name], `Unavailable ${label} (ID ${proposal[name]})`); control.value = proposal[name]; }
      row.insertCell().append(control);
      const changed = (event) => {
        if (row.dataset.kind === "transfer" && name === "toAccountId" && event.type === "change" && usePendingTransferDescription(row)) return;
        updatePendingRowActions(row); previewPendingRow(row);
      };
      control.addEventListener("input", changed);
      control.addEventListener("change", changed);
      control.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && control.tagName === "INPUT" && row.classList.contains("unsavedRow")) {
          event.preventDefault(); if (!event.repeat) savePendingRow(row);
        }
      });
    }
    const status = document.createElement("div"); status.id = `pending-error-${proposal.id}`; status.dataset.pendingStatus = "true"; status.className = "formHint"; status.setAttribute("role", "status"); status.hidden = true; row.lastElementChild.append(status);
    row.savedDraft = pendingDraft(row);
    const actions = row.insertCell();
    const save = document.createElement("button"); save.type = "button"; save.textContent = "Save Row"; save.dataset.pendingSave = "true"; save.hidden = true;
    save.addEventListener("click", () => savePendingRow(row));
    const cancel = document.createElement("button"); cancel.type = "button"; cancel.textContent = "Cancel Changes"; cancel.dataset.pendingCancel = "true"; cancel.hidden = true;
    cancel.addEventListener("click", () => cancelPendingRowChanges(row));
    const saveActions = document.createElement("span"); saveActions.className = "pendingSaveActions";
    saveActions.append(save, cancel); actions.append(saveActions, " ");
    if (proposal.kind === "transfer") {
      const defaultDescription = document.createElement("button"); defaultDescription.type = "button"; defaultDescription.textContent = "Use default description";
      defaultDescription.dataset.pendingDefaultDescription = "true";
      defaultDescription.setAttribute("aria-label", `Use default description for proposal ${proposal.id}`);
      defaultDescription.addEventListener("click", () => usePendingTransferDescription(row));
      actions.append(defaultDescription, " ");
    }
    updatePendingRowActions(row);
    previews.push(previewPendingRow(row, false));
  }
  enhanceMoneyInputs(transactionBody); enhanceMoneyInputs(transferBody);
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
    if (approveAll && JSON.stringify(draft) !== JSON.stringify(row.savedDraft)) {
      showPendingRowError(row, {message: "Save or cancel this row’s edits."}, true);
      showFormError(form, {message: "Save or cancel the marked row’s edits."});
      return;
    }
    if (decision === "approve" && (!row.previewValid || row.previewSignature !== JSON.stringify(draft))) {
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
    rows.push(decision === "approve" ? {...draft, reviewedRole: row.reviewedRole, reviewVersion: row.reviewVersion} : {id: draft.id, reviewVersion: row.reviewVersion});
  }
  const transactionCount = selected.filter((row) => row.dataset.kind === "transaction").length;
  if (approveAll && !window.confirm(`Approve all ${rows.length} pending items — ${transactionCount} transactions and ${rows.length - transactionCount} transfers? This will add them to your ledger.`)) return;
  if (decision === "reject" && selected.some((row) => row.dataset.kind === "transfer") && !window.confirm(`Reject ${rows.length} selected pending item${rows.length === 1 ? "" : "s"} - ${transactionCount} transactions and ${rows.length - transactionCount} transfers? This cannot be undone.`)) return;
  pendingDecisionBusy = true;
  try {
    let result;
    try { result = await api("/api/pending/decision", {method: "POST", body: JSON.stringify({decision, rows, approveAll})}); }
    catch (error) {
      showFormError(form, error);
      const row = selected.find((item) => Number(item.dataset.id) === error.rowId);
      if (row) showPendingRowError(row, error, true);
      if (error.code === "pendingStale" || error.unconfirmed) showPendingRefresh();
      if (error.code === "pendingRoleChanged" && row) await previewPendingRow(row);
      return;
    }
    const action = decision === "approve" ? "Approved" : "Rejected";
    const confirmed = `${action} ${result.count} item${result.count === 1 ? "" : "s"}.`;
    const drafts = allRows.filter((row) => !selected.includes(row) && row.classList.contains("unsavedRow")).map((row) => ({id: row.dataset.id, draft: pendingDraft(row)}));
    selected.forEach((row) => row.remove());
    try {
      await loadPendingReview();
      for (const saved of drafts) {
        const row = pendingReviewElements().find((item) => item.dataset.id === saved.id);
        if (!row) continue;
        for (const control of row.querySelectorAll("[data-pending-field]")) control.value = saved.draft[control.dataset.pendingField];
        updatePendingRowActions(row);
        await previewPendingRow(row);
      }
    } catch {
      showPendingRefresh();
      showFormError(form, {message: `${confirmed} Pending couldn’t refresh.`});
      sendNotification(confirmed);
      return;
    }
    if (decision === "approve" && result.count === 1 && rows.length === 1) {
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
document.querySelector("#pendingForm").addEventListener("submit", (event) => { event.preventDefault(); decidePendingSelection("approve"); });
document.querySelector("#approveAllPendingButton").addEventListener("click", () => decidePendingSelection("approve", true));
document.querySelector("#rejectPendingButton").addEventListener("click", () => decidePendingSelection("reject"));
function entryRequestId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
}

function configurePendingEntry(kind, editing, ledgerPath = null) {
  const form = document.querySelector(`#${kind.toLowerCase()}Form`);
  form.pendingRequestId = entryRequestId(); form.pendingBusy = false;
  form.pendingSubmissionBody = null;
  form.movePath = ledgerPath;
  form.moveSnapshot = ledgerPath ? api(`${ledgerPath}/pending-snapshot`).then((result) => {
    const original = JSON.parse(form.dataset.originalValues), first = result.snapshot[0];
    const matches = original.date === first.date && original.description === first.description && (kind === "Transfer" ? Number(original.fromAccountId) === first.accountId && Number(original.toAccountId) === result.snapshot[1].accountId && original.amount === first.enteredAmount : Number(original.accountId) === first.accountId && Number(original.categoryId) === first.categoryId && original.pinned === Boolean(first.pinned) && original.amount === first.enteredAmount);
    return matches ? {snapshot: result.snapshot} : {error: new Error("This entry changed. Reopen it before moving to Pending.")};
  }).catch((error) => ({error})) : null;
  document.querySelector(`#save${kind}PendingButton`).hidden = editing;
  document.querySelector(`#move${kind}PendingButton`).hidden = !editing || !ledgerPath;
  updatePendingEntryAvailability();
}

function updatePendingEntryAvailability() {
  const button = document.querySelector("#saveTransactionPendingButton");
  const paired = document.querySelector("#alsoLogReimbursement").checked;
  button.disabled = paired;
  let hint = document.querySelector("#pendingReimbursementHint");
  if (!hint) { hint = document.createElement("p"); hint.id = "pendingReimbursementHint"; hint.className = "formHint"; button.closest(".dialogActions").before(hint); }
  hint.hidden = !paired || button.hidden;
  hint.textContent = "Uncheck Also log reimbursement to save as Pending.";
}

function entryPayload(kind) {
  if (kind === "Transfer") return {type: "transfer", date: document.querySelector("#transferDate").value, fromAccountId: Number(document.querySelector("#transferFromAccount").value), toAccountId: Number(document.querySelector("#transferToAccount").value), description: document.querySelector("#transferDescription").value, amount: document.querySelector("#transferAmount").value};
  return {date: document.querySelector("#transactionDate").value, accountId: Number(document.querySelector("#transactionAccount").value), description: document.querySelector("#transactionDescription").value, categoryId: Number(document.querySelector("#transactionCategory").value), amount: document.querySelector("#transactionAmount").value, pinned: document.querySelector("#transactionPinned").checked};
}

async function saveEntryPending(kind) {
  const form = document.querySelector(`#${kind.toLowerCase()}Form`);
  if (form.pendingBusy || !form.reportValidity()) return;
  if (kind === "Transaction" && document.querySelector("#alsoLogReimbursement").checked) {
    showFormError(form, {message: "Uncheck Also log reimbursement to save as Pending."});
    return;
  }
  const body = JSON.stringify({submissionId: form.pendingRequestId, ...entryPayload(kind)});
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
  if (currentPath === "/new") window.location.assign(ledgerUrl("/"));
  else await refreshAfterSave(async () => { await refreshDailyPage(); await refreshPendingCount(); }, "Saved to Pending. Couldn’t refresh.");
}

async function moveEntryPending(kind) {
  const form = document.querySelector(`#${kind.toLowerCase()}Form`);
  if (form.pendingBusy || !form.movePath) return;
  showFormError(form, {message: ""});
  form.pendingBusy = true;
  try {
    const payload = entryPayload(kind), {type, ...ordinaryFields} = payload;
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
document.querySelector("#alsoLogReimbursement").addEventListener("change", updatePendingEntryAvailability);
document.querySelector("#accountActive").addEventListener("change", () => {
  const active = document.querySelector("#accountActive").checked, pin = document.querySelector("#accountPinnedForSelection");
  pin.disabled = !active; if (!active) pin.checked = false;
});

function updateRequiredTemplateLink(prefix, editing) {
  const select = document.querySelector(`#${prefix}Template`), target = document.querySelector(`#${prefix}TemplateEditLink`);
  target.replaceChildren();
  const selected = templates.find((template) => template.active && template.id === Number(select.value));
  target.hidden = !editing || !selected;
  if (target.hidden) return;
  const link = document.createElement("a"); link.href = `/settings?highlightTemplate=${selected.id}#templates`;
  link.textContent = `Edit "${selected.name}" in Settings — Templates`; target.append(link);
}

function highlightSettingsTemplate() {
  const value = new URLSearchParams(location.search).get("highlightTemplate");
  if (!/^[1-9]\d*$/.test(value || "") || location.hash !== "#templates") return;
  const target = [...completeExpenseTemplates(), ...incomeTemplates()].find((template) => String(template.id) === value);
  const row = target && document.querySelector(`#templateRows tr[data-template-id="${target.id}"]`);
  if (!row) return;
  row.scrollIntoView({block: "center"}); row.classList.add("templateHighlight");
  window.setTimeout(() => row.classList.remove("templateHighlight"), 4000);
}

for (const [prefix, id] of [["sinkingFund", "sinkingFundId"], ["expectedIncome", "expectedIncomeId"]]) {
  document.querySelector(`#${prefix}Template`).addEventListener("change", () => updateRequiredTemplateLink(prefix, Boolean(document.querySelector(`#${id}`).value)));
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
  for (const id of ["ledgerNameForm", "budgetSettingsForm", "integrationTransferSettingsForm", "sharingInviteForm"]) {
    const form = document.querySelector(`#${id}`); ledgerFormFingerprints.set(form, formFingerprint(form));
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
    if (target.origin === location.origin && !["/sign-in", "/docs", "/openapi.json"].includes(target.pathname) && !link.getAttribute("href").startsWith("#")) link.href = ledgerUrl(target);
  }, true);
  preserveLedgerLinks();
  window.addEventListener("popstate", (event) => {
    if (new URL(location.href).searchParams.get("ledger") !== browserSession.ledgerId) { event.stopImmediatePropagation(); location.reload(); }
  }, true);
}

function sharingAction(cell, label, action) {
  const button = document.createElement("button"); button.type = "button"; button.textContent = label;
  button.dataset.viewControl = "true";
  button.addEventListener("click", action); cell.append(button); return button;
}

async function loadSharing() {
  const sharing = await api("/api/sharing");
  const body = document.querySelector("#sharingMemberRows"); body.replaceChildren();
  const isOwner = browserSession.role === "owner";
  document.querySelector("#sharingInviteEntry").hidden = !isOwner;
  document.querySelector("#sentInvitations").hidden = !isOwner;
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

for (const button of document.querySelectorAll("[data-create-ledger]")) button.addEventListener("click", () => {
  const form = document.querySelector("#createLedgerForm"); form.reset(); showFormError(form, {message: ""});
  document.querySelector("#newLedgerName").disabled = false;
  document.querySelector("#newLedgerName").value = browserSession.defaultLedgerName || "";
  document.querySelector("#createLedgerDialog").showModal();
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
    if (!link.getAttribute("href").startsWith("#") && target.origin === location.origin && ["/", "/new", "/transactions", "/budget", "/simulator", "/settings", "/pending", "/api/backup", "/api/package", "/api/package-no-db"].includes(target.pathname)) link.href = ledgerUrl(target);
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
      setDashboardLastYearOption(control, snapshot.dashboard?.lastYearAvailable);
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
    if (["ledgerSelect", "clearOfflineButton"].includes(control.id) || control.hasAttribute("data-close")) continue;
    if (!offlineDisabledControls.has(control)) offlineDisabledControls.set(control, control.disabled);
    control.disabled = true;
  }
}
function offlineUpdatedLabel(savedAt, currentDate = new Date()) {
  const savedDate = new Date(savedAt);
  if (Number.isNaN(savedDate.getTime())) return "Updated time unavailable";
  const time = savedDate.toLocaleTimeString("en-US", {hour: "numeric", minute: "2-digit"});
  if (localCalendarDate(savedDate) === localCalendarDate(currentDate)) return `Updated ${time}`;
  const dateOptions = {month: "short", day: "numeric"};
  if (savedDate.getFullYear() !== currentDate.getFullYear()) dateOptions.year = "numeric";
  return `Updated ${savedDate.toLocaleDateString("en-US", dateOptions)}, ${time}`;
}
function offlineStatus(snapshot) {
  const navigation = document.querySelector("#offlineNavigation");
  navigation.replaceChildren(document.createTextNode("Offline"));
  if (snapshot) {
    const timestamp = document.createElement("time");
    timestamp.dateTime = snapshot.savedAt;
    timestamp.textContent = offlineUpdatedLabel(snapshot.savedAt);
    timestamp.title = new Date(snapshot.savedAt).toLocaleString();
    navigation.append(document.createTextNode(" · "), timestamp);
  } else navigation.append(document.createTextNode(" · Dashboard unavailable"));
  navigation.hidden = false;
  document.querySelector("#mainNavigation").hidden = false;
  for (const link of document.querySelectorAll(".onlineNavigationLink")) link.hidden = true;
  const dashboardLink = document.querySelector("#dashboardNavigationLink");
  dashboardLink.setAttribute("aria-disabled", snapshot ? "false" : "true");
  if (snapshot) dashboardLink.href = ledgerUrl("/", snapshot.ledgerId);
  if (!document.querySelector("#dashboardPage").hidden) dashboardLink.setAttribute("aria-current", "page");
  else dashboardLink.removeAttribute("aria-current");
  const settingsLink = document.querySelector("header .settingsLink");
  if (!document.querySelector("#offlineSettings").hidden) settingsLink.setAttribute("aria-current", "page");
  else settingsLink.removeAttribute("aria-current");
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
  for (const page of document.querySelectorAll("main > section")) page.hidden = page.id !== "dashboardPage";
  document.querySelector("#offlineSettings").hidden = true;
  offlineStatus(snapshot);
  if (!snapshot) {
    document.querySelector("#dashboardPage").hidden = true;
    document.querySelector("#offlineSettings").hidden = false;
    document.querySelector("#offlineCacheStatus").textContent = "Offline Dashboard unavailable. Reconnect to save a fresh snapshot.";
  }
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
  offlineMode = true;
  cachedBalanceSnapshot = null;
  document.body.dataset.cachedBalances = "false";
  document.body.dataset.offline = "true";
  offlineColdStart = !lifecycleReady;
  document.querySelector("#invitationBanner").hidden = true;
  document.querySelector("#dashboardRefreshMessage").textContent = "";
  document.querySelector("#dashboardRefreshRetry").hidden = true;
  closeNotification();
  let cached;
  try { cached = await OfflineFinance.available(browserSession?.userId); } catch { cached = {snapshots: []}; }
  const requested = browserSession?.ledgerId || new URL(location.href).searchParams.get("ledger") || cached.active?.ledgerId;
  const snapshot = cached.snapshots.find((item) => item.ledgerId === requested) || cached.snapshots[0];
  offlineSnapshot = snapshot || null;
  if (offlineColdStart || ["/", "/new"].includes(currentPath)) {
    await showOfflineDashboard(snapshot);
    if (!["/", "/new", "/settings"].includes(currentPath)) document.querySelector("#ledgerSwitchError").textContent = "This page needs a connection. Showing the cached Dashboard.";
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
      const dashboard = await api(`/api/dashboard?${dashboardQuery()}`, {background: true});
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
