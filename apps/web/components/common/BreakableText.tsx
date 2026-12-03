import { Fragment } from "react";

/**
 * Identifiers, paths and DOIs break after a slash, hyphen, dot or underscore, never in the middle
 * of a word. A `<wbr>` marks each place a line may break; `overflow-wrap: break-word` on the
 * parent stays as the last resort for a single very long segment.
 */
const BREAK_AFTER = "/-._";

export function BreakableText({ text }: { text: string }) {
  const pieces: string[] = [];
  let current = "";
  for (const ch of text) {
    current += ch;
    if (BREAK_AFTER.includes(ch)) {
      pieces.push(current);
      current = "";
    }
  }
  if (current) pieces.push(current);

  return (
    <>
      {pieces.map((piece, i) => (
        <Fragment key={`${i}-${piece}`}>
          {piece}
          {i < pieces.length - 1 ? <wbr /> : null}
        </Fragment>
      ))}
    </>
  );
}
