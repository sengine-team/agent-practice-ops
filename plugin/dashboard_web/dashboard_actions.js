import { action, detailPath, get } from "./dashboard_api.js";

export function actionForm(byId, context, refresh) {
  let draft = null;
  let sending = false;
  const confirmation = byId("confirm-action");
  const review = byId("review-action");
  const choice = byId("action-choice");
  const reply = byId("action-text");
  const actionStatus = byId("action-status");
  const receiptStatus = byId("receipt-status");
  const inputLabels = { "hold.release": "Release note", "hold.add": "Reason", "decision.answer": "Reply" };
  const checkReceipt = byId("check-receipt");
  const receiptKey = "dashboard-request-id";
  const actionNames = {
    "decision.answer": "Answer decision", "hold.release": "Release hold", "hold.add": "Place hold",
  };

  function displayReceipt(result) {
    const receipt = result.receipt ?? result;
    const labels = { recorded: "Recorded", routed: "Routed", acknowledged: "Acknowledged",
      held: "Held", released: "Released" };
    receiptStatus.textContent = `${labels[result.routing_status ?? receipt.state]} · ${receipt.target_id} · ${receipt.request_id}`;
  }

  async function recover() {
    const { token } = context();
    const id = sessionStorage.getItem(receiptKey);
    if (!id) return;
    try {
      const result = await action(token, id);
      if (result) displayReceipt(result);
      else receiptStatus.textContent = `No receipt found for request ${id}`;
    } catch (error) {
      receiptStatus.textContent = `${error.message} · Request ${id}`;
    }
  }
  checkReceipt.addEventListener("click", recover);

  function paint(id, kind, data) {
    const previous = draft?.id === id && draft.kind === kind ? draft : null;
    draft = previous?.revision === data.revision ? previous
      : { id, kind, revision: data.revision, text: previous?.text };
    const choices = kind === "decision.answer" ? data.item.choices ?? [] : [];
    choice.replaceChildren(...choices.map(({ id, label }) => new Option(label, id)));
    choice.parentElement.hidden = !choices.length;
    reply.parentElement.hidden = !!choices.length;
    reply.parentElement.firstChild.textContent = inputLabels[kind];
    reply.value = draft.text ?? "";
    choice.value = draft.choice ?? (choices[0]?.id || "");
    choice.disabled = reply.disabled = !!draft.payload;
    const scope = [data.item.repo, data.item.division, data.item.branch, data.item.target_id].filter(Boolean);
    byId("action-scope").textContent = [`${actionNames[kind]} · ${id}`, ...scope,
      data.item.question ?? data.item.reason].filter(Boolean).join("\n");
    confirmation.hidden = false;
    review.hidden = true;
    const field = choices.length ? choice : reply;
    (field.disabled ? confirmation.querySelector('[type="submit"]') : field).focus();
  }

  review.addEventListener("click", async () => {
    const { token, target } = context();
    if (!target || sending) return;
    const selected = target;
    try {
      const detail = await get(detailPath(selected.kind, selected.id), token);
      if (selected !== context().target) return;
      const data = detail?.data;
      const kind = data?.allowed_actions?.[0];
      if (!actionNames[kind]) {
        actionStatus.textContent = "This action is no longer available. Refresh the details.";
        return;
      }
      paint(selected.id, kind, data);
    } catch (error) {
      actionStatus.textContent = error.message;
    }
  });

  reply.addEventListener("input", () => { if (draft) draft.text = reply.value; });
  choice.addEventListener("change", () => { if (draft) draft.choice = choice.value; });
  byId("cancel-action").addEventListener("click", () => {
    confirmation.hidden = true;
    review.hidden = false;
    review.focus();
  });

  confirmation.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!draft || sending) return;
    const selected = draft;
    const inputs = { "hold.release": "note", "hold.add": "reason" };
    const field = inputs[selected.kind] ?? (choice.parentElement.hidden ? "reply" : "choice_id");
    const value = field === "choice_id" ? choice.value : reply.value.trim();
    if (!selected.payload && !value) {
      actionStatus.textContent = "Enter a value before confirming.";
      return;
    }
    const { token } = context();
    const retry = !!selected.payload;
    const payload = selected.payload ??= { request_id: crypto.randomUUID(), kind: selected.kind,
      target_id: selected.id, expected_revision: selected.revision, input: { [field]: value } };
    sessionStorage.setItem(receiptKey, payload.request_id);
    checkReceipt.hidden = false;
    sending = choice.disabled = reply.disabled = true;
    actionStatus.textContent = `Submitting request ${payload.request_id}…`;
    try {
      const result = (retry && await action(token, payload.request_id)) || await action(token, payload.request_id, payload);
      displayReceipt(result);
      actionStatus.textContent = "";
      draft = null;
      confirmation.hidden = true;
      refresh();
    } catch (error) {
      actionStatus.textContent = `${error.message} · Request ${payload.request_id}`;
      if (error.retryable === false) {
        selected.payload = null;
        confirmation.hidden = true;
        refresh();
      }
    } finally {
      sending = false;
    }
  });

  return {
    hide() { confirmation.hidden = review.hidden = true; },
    render(allowed) { review.hidden = !confirmation.hidden || !allowed; },
    connect() {
      checkReceipt.hidden = !sessionStorage.getItem(receiptKey);
      void recover();
    },
  };
}
