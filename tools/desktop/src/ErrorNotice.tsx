// The dismissible error notice at the top of the main view. An engine refusal reaches it as String(reason),
// including KG-01c's installation_changed hold, which Library.read() raises during the snapshot a load or refresh reads.
export default function ErrorNotice({ error, onDismiss }: { error: string; onDismiss: () => void }) {
  if (!error) return null;
  return <div className="notice error" role="alert">{error}<button className="text-button" aria-label="Dismiss error" onClick={onDismiss}>×</button></div>;
}
