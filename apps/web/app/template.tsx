/**
 * Page transition. A template remounts on every navigation, so the CSS animation in
 * `globals.css` (`.page-enter`: opacity and a 6px rise over --dur-page) plays once per page.
 * It is plain CSS so the content is visible without scripting; reduced motion switches it off.
 */
export default function Template({ children }: { children: React.ReactNode }) {
  return <div className="page-enter">{children}</div>;
}
