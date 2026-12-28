import { action, detailPath, get, receiptText, recoverReceipt } from "./dashboard_api.js";

export function actionForm(byId, context, refresh) {
  let draft = null;
  let sending = false;
  const confirmation = byId("confirm-action");
  const review = byId("review-actions");
  const choice = byId("action-choice");
  const reply = byId("action-text");
  const actionStatus = byId("action-status");
  const receiptStatus = byId("receipt-status");
  const inputLabels = { "hold.release": "Release note", "hold.add": "Reason", "decision.close": "Reason", "decision.defer": "Reason", "decision.answer": "Reply" };
  const checkReceipt = byId("check-receipt");
  const receiptKey = "dashboard-request-id";
  const actionNames = {
    "decision.answer": "Answer decision", "decision.close": "Close decision",
    "decision.defer": "Defer decision", "hold.release": "Release hold", "hold.add": "Place hold",
  };

  function recover() {
    return recoverReceipt(context().token, sessionStorage.getItem(receiptKey), receiptStatus);
  }
  checkReceipt.addEventListener("click", recover);

  function paint(id, kind, data) {
    const previous = draft?.id === id && draft.kind === kind ? draft : null;
    draft = previous?.revision === data.revision ? previous
      : { id, kind, revision: data.revision, text: previous?.text };
    const choices = kind === "decision.answer" ? data.item.choices ?? [] : [];
    choice.replaceChildren(new Option("Use a written reply", ""),
      ...choices.map(({ id, label }) => new Option(label, id)));
    choice.parentElement.hidden = !choices.length;
    reply.parentElement.firstChild.textContent = inputLabels[kind];
    reply.value = draft.text ?? "";
    choice.value = choices.some(({ id }) => id === draft.choice) ? draft.choice : "";
    reply.parentElement.hidden = !!choice.value;
    choice.disabled = reply.disabled = !!draft.payload;
    const scope = [data.item.repo, data.item.division, data.item.branch, data.item.target_id].filter(Boolean);
    byId("action-scope").textContent = [`${actionNames[kind]} · ${id}`, ...scope,
      data.item.question ?? data.item.reason].filter(Boolean).join("\n");
    confirmation.hidden = false;
    review.hidden = true;
    const field = choices.length ? choice : reply;
    (field.disabled ? confirmation.querySelector('[type="submit"]') : field).focus();
  }

  async function reviewAction(kind) {
    const { token, target } = context();
    if (!target || sending) return;
    const selected = target;
    try {
      const detail = await get(detailPath(selected.kind, selected.id), token);
      if (selected !== context().target) return;
      const data = detail?.data;
      if (!data?.allowed_actions?.includes(kind)) {
        actionStatus.textContent = "This action is no longer available. Refresh the details.";
        return;
      }
      paint(selected.id, kind, data);
    } catch (error) {
      actionStatus.textContent = error.message;
    }
  }

  reply.addEventListener("input", () => { draft.text = reply.value; });
  choice.addEventListener("change", () => {
    draft.choice = choice.value;
    reply.parentElement.hidden = !!choice.value;
  });
  byId("cancel-action").addEventListener("click", () => {
    confirmation.hidden = true;
    review.hidden = false;
    review.querySelector("button")?.focus();
  });

  confirmation.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!draft || sending) return;
    const selected = draft;
    const inputs = { "hold.release": "note", "hold.add": "reason",
      "decision.close": "reason", "decision.defer": "reason" };
    const field = inputs[selected.kind] ?? (choice.value ? "choice_id" : "reply");
    const value = field === "choice_id" ? choice.value : reply.value;
    if (!selected.payload && !value.trim()) {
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
      receiptStatus.textContent = receiptText(result);
      void recover();
      if (draft === selected) {
        actionStatus.textContent = "";
        draft = null;
        confirmation.hidden = true;
      }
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
    hide() {
      draft = null;
      confirmation.hidden = review.hidden = true;
      actionStatus.textContent = "";
    },
    render(data) {
      if (draft?.revision !== data?.revision && !draft?.payload && !confirmation.hidden) {
        confirmation.hidden = true;
        actionStatus.textContent = "This decision changed. Review the current details before confirming.";
      }
      const kinds = data?.allowed_actions ?? [];
      if (review.dataset.kinds !== kinds.join(",")) {
        review.dataset.kinds = kinds.join(",");
        review.replaceChildren(...kinds.map((kind) => {
          const item = document.createElement("button");
          item.type = "button";
          item.textContent = actionNames[kind];
          item.addEventListener("click", () => void reviewAction(kind));
          return item;
        }));
      }
      review.hidden = !confirmation.hidden || !kinds.length;
    },
    connect() {
      checkReceipt.hidden = !sessionStorage.getItem(receiptKey);
      void recover();
    },
  };
}
