import { ArrowLeft } from "lucide-react";

/** "← All drafts": back from a draft (or the new draft form) to the topic's drafts. */
export function BackToDrafts({ onBack }: { onBack: () => void }) {
  return <button type="button" className="ghost-button write-back" onClick={onBack}><ArrowLeft size={14} /> All drafts</button>;
}
