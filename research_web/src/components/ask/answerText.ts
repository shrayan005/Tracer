// Small text helpers for an answer (pure, so they are tested without a browser).

/** "The mean was 3.2%." -> ["The mean was ", "3.2%."]: the last word goes with the sentence's source number,
 *  so a line never starts with a lone number. */
export function splitLastWord(text: string): [string, string] {
  const at = text.search(/\S+\s*$/);
  return at > 0 ? [text.slice(0, at), text.slice(at)] : ["", text];
}
