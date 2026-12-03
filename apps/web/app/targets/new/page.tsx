import type { Metadata } from "next";
import { IllustrativeNote } from "@/components/common/IllustrativeNote";
import { AddTargetTabs } from "@/components/targets/AddTargetTabs";
import { addTarget } from "@/app/targets/new/actions";

export const metadata: Metadata = {
  title: "Add a target",
  description:
    "Add a paper, a person, an institution or a unit of one. Notebook Necromancer then checks the links and re-runs the notebooks on the schedule you choose.",
};

/**
 * The submission form. Server Component: it holds the page text and hands the Server Action to
 * the client form. The panel never calls the resolver, so the form shows nothing the engine has
 * not written.
 */
export default function NewTargetPage() {
  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <div className="grid gap-x-16 gap-y-10 lg:grid-cols-[minmax(0,40rem)_minmax(0,1fr)]">
        <div className="min-w-0">
          <h1 className="text-2xl">Add a target</h1>
          <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
            A target is a paper, a person, an institution or a unit of one. After you add it, the
            engine checks the links and re-runs the notebooks underneath, and reports what it
            found.
          </p>
          <IllustrativeNote className="mt-3">
            Design stub: submitting checks the input and shows the result. Nothing is saved and no
            engine job is created yet.
          </IllustrativeNote>

          <AddTargetTabs action={addTarget} className="mt-8" />
        </div>

        <aside aria-labelledby="after-title" className="min-w-0 lg:pt-1">
          <h2 id="after-title" className="text-lg">
            After you add a target
          </h2>
          <ol className="mt-3 grid max-w-[44ch] gap-4 border-l border-rule-strong pl-5">
            <li>
              <p className="font-medium">The engine resolves the identifier</p>
              <p className="text-[0.9375rem] text-ink-soft">
                Until it has, the page shows what you typed and nothing more.
              </p>
            </li>
            <li>
              <p className="font-medium">The link check and the code check run</p>
              <p className="text-[0.9375rem] text-ink-soft">
                Each on the frequency you chose. The code check re-runs the notebook in a sandbox
                with no network.
              </p>
            </li>
            <li>
              <p className="font-medium">A report follows each check</p>
              <p className="text-[0.9375rem] text-ink-soft">
                It lists what was tried and what worked. Your channel gets a short note. The
                decision about any fix stays with the author.
              </p>
            </li>
          </ol>
          <p className="mt-6 max-w-[44ch] text-sm text-ink-soft">
            Format detection on this page reads only the shape of what you type. It looks nothing
            up.
          </p>
        </aside>
      </div>
    </div>
  );
}
