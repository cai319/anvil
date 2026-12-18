/**
 * Inline, recoverable error strip.
 *
 * Used when a load failed but the page shell should stay mounted: the user can
 * retry without reloading the whole app. The message is cleared by the caller
 * as soon as a later load succeeds.
 */
export function ErrorNotice({
  message,
  onRetry,
  retrying = false,
}: {
  message: string;
  onRetry?: () => void;
  retrying?: boolean;
}) {
  return (
    <div className="panel-error" role="alert">
      <p className="error">{message}</p>
      {onRetry && (
        <button type="button" onClick={onRetry} disabled={retrying}>
          {retrying ? "重试中…" : "重试"}
        </button>
      )}
    </div>
  );
}
