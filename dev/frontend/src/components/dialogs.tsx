import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { canCloseOnBackdrop } from "../dialogGuard";
import { Icon } from "./Icon";

/**
 * In-app confirmation / prompt dialogs.
 *
 * HITL decisions must not use browser confirm()/prompt() windows (owner rule):
 * approvals, deletions and resets stay inside the app UI.
 */

interface DialogOptions {
  title: string;
  message?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  /** When set, renders an input/textarea and resolves with its value. */
  input?: {
    label?: string;
    placeholder?: string;
    initial?: string;
    multiline?: boolean;
  };
  /** Reject confirm while the input is empty (prompt dialogs only). */
  inputRequired?: boolean;
  /** Radio choices rendered by ``choiceDialog``. */
  choices?: { label: string; value: string; hint?: string }[];
  choicesLabel?: string;
}

type Request =
  | { kind: "confirm"; opts: DialogOptions; resolve: (value: boolean) => void }
  | { kind: "prompt"; opts: DialogOptions; resolve: (value: string | null) => void }
  | { kind: "choice"; opts: DialogOptions; resolve: (value: string | null) => void };

let pushRequest: ((req: Request) => void) | null = null;
// DialogHost 尚未挂载（或极早点击）时先缓冲，挂载后立即消费，避免 Promise 永久悬挂。
const pendingRequests: Request[] = [];

function enqueue(req: Request): Promise<boolean | string | null> {
  return new Promise((resolve) => {
    req.resolve = resolve as never;
    if (pushRequest) pushRequest(req);
    else pendingRequests.push(req);
  });
}

export function confirmDialog(opts: DialogOptions): Promise<boolean> {
  return enqueue({ kind: "confirm", opts, resolve: () => {} }) as Promise<boolean>;
}

export function promptDialog(opts: DialogOptions): Promise<string | null> {
  return enqueue({ kind: "prompt", opts, resolve: () => {} }) as Promise<string | null>;
}

/** Resolve with the selected choice value, or ``null`` when cancelled. */
export function choiceDialog(opts: DialogOptions): Promise<string | null> {
  return enqueue({ kind: "choice", opts, resolve: () => {} }) as Promise<string | null>;
}

export function DialogHost() {
  const [queue, setQueue] = useState<Request[]>([]);
  const [value, setValue] = useState("");
  const req = queue[0] ?? null;
  const valueRef = useRef("");
  const doneRef = useRef(false);
  const activeReqRef = useRef<Request | null>(null);
  const openedAtRef = useRef(0);
  // 在提交阶段前记录弹层出现时间：触发按钮的连点第二下会落在遮罩上，需被忽略。
  if (req !== activeReqRef.current) {
    activeReqRef.current = req;
    openedAtRef.current = req ? Date.now() : 0;
  }

  useEffect(() => {
    pushRequest = (next) => setQueue((prev) => [...prev, next]);
    if (pendingRequests.length > 0) {
      const buffered = pendingRequests.splice(0);
      setQueue((prev) => [...prev, ...buffered]);
    }
    return () => { pushRequest = null; };
  }, []);

  useEffect(() => {
    const initial = req?.kind === "prompt"
      ? (req.opts.input?.initial ?? "")
      : req?.kind === "choice"
        ? (req.opts.choices?.[0]?.value ?? "")
        : "";
    valueRef.current = initial;
    doneRef.current = false;
    setValue(initial);
  }, [req]);

  useEffect(() => {
    if (!req) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") finish(req.kind === "confirm" ? false : null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [req]);

  if (!req) return null;

  const opts = req.opts;
  const isPrompt = req.kind === "prompt";
  const isChoice = req.kind === "choice";
  const disabled = Boolean(isPrompt && opts.inputRequired && !value.trim());

  const finish = (result: boolean | string | null) => {
    if (doneRef.current || !queue.length) return;
    doneRef.current = true;
    req.resolve(result as never);
    setQueue((prev) => prev.slice(1));
  };

  return createPortal(
    <div className="modal-overlay"
      onMouseDown={(e) => e.target === e.currentTarget
        && canCloseOnBackdrop(openedAtRef.current, e.detail)
        && finish(req.kind === "confirm" ? false : null)}>
      <div className="modal confirm-dialog" role="dialog" aria-modal="true"
        aria-label={opts.title}>
        <div className="modal-head">
          <h2>{opts.title}</h2>
          <button className="modal-close" aria-label="关闭"
            onClick={() => finish(req.kind === "confirm" ? false : null)}>
            <Icon name="x" size={14} />
          </button>
        </div>
        {opts.message && <div className="confirm-message">{opts.message}</div>}
        {isPrompt && (
          <label className="field">
            {opts.input?.label && <span>{opts.input.label}</span>}
            {opts.input?.multiline ? (
              <textarea autoFocus value={value} placeholder={opts.input?.placeholder}
                onChange={(e) => { valueRef.current = e.target.value; setValue(e.target.value); }} />
            ) : (
              <input autoFocus value={value} placeholder={opts.input?.placeholder}
                onChange={(e) => { valueRef.current = e.target.value; setValue(e.target.value); }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !disabled) finish(valueRef.current);
                }} />
            )}
          </label>
        )}
        {isChoice && opts.choices && (
          <div className="field" role="radiogroup" aria-label={opts.choicesLabel}>
            {opts.choicesLabel && <span>{opts.choicesLabel}</span>}
            {opts.choices.map((choice) => (
              <label key={choice.value} className="confirm-choice">
                <input
                  type="radio"
                  name="dialog-choice"
                  checked={value === choice.value}
                  onChange={() => { valueRef.current = choice.value; setValue(choice.value); }}
                />
                <span>
                  {choice.label}
                  {choice.hint && <span className="muted"> · {choice.hint}</span>}
                </span>
              </label>
            ))}
          </div>
        )}
        <div className="modal-actions">
          <button className="small"
            onClick={() => finish(req.kind === "confirm" ? false : null)}>
            {opts.cancelLabel ?? "取消"}
          </button>
          <button className={opts.danger ? "danger" : "primary"} disabled={disabled}
            onClick={() => finish(req.kind === "confirm" ? true : valueRef.current)}>
            {opts.confirmLabel ?? (isPrompt || isChoice ? "确定" : "确认")}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
