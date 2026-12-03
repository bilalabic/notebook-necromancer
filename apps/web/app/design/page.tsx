import type { Metadata } from "next";
import Link from "next/link";
import { addTarget } from "@/app/targets/new/actions";
import { ControlStates } from "@/app/design/_parts/ControlStates";
import {
  designClaims,
  designFindings,
  designLinks,
  formDemos,
  sparkSamples,
  stagesEndedEarly,
  stagesRunning,
  stagesSkipped,
  tagContrast,
  tagFieldsFor,
} from "@/app/design/_parts/fixtures";
import { RegisterSection } from "@/app/design/_parts/RegisterSection";
import { RetryDemo } from "@/app/design/_parts/RetryDemo";
import { Section, Specimen } from "@/app/design/_parts/Section";
import { StrokeVocabulary, TraceModes } from "@/app/design/_parts/TraceDemos";
import { AccessionTag } from "@/components/common/AccessionTag";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorState } from "@/components/common/ErrorState";
import { IllustrativeNote } from "@/components/common/IllustrativeNote";
import { LiveCounter } from "@/components/landing/LiveCounter";
import { BadgePreview } from "@/components/report/BadgePreview";
import { ClaimTable } from "@/components/report/ClaimTable";
import { CurrentVersion } from "@/components/report/CurrentVersion";
import { DiffView } from "@/components/report/DiffView";
import { EnvironmentList } from "@/components/report/EnvironmentList";
import { FindingCard } from "@/components/report/FindingCard";
import { LinksSection } from "@/components/report/LinksSection";
import { RemovalRequest } from "@/components/report/RemovalRequest";
import { FailedCheckNote } from "@/components/status/FailedCheckNote";
import { PulseHistory } from "@/components/status/PulseHistory";
import { PulseLine } from "@/components/status/PulseLine";
import { StatusBadge } from "@/components/status/StatusBadge";
import { AddTargetTabs } from "@/components/targets/AddTargetTabs";
import { Timeline } from "@/components/timeline/Timeline";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { DEMO_TODAY, demoPapers, emogiReport, getBoardCounters, getPaper } from "@/lib/demo";
import { accessionNumber } from "@/lib/format";
import { LABEL_ORDER, LABELS } from "@/lib/labels";
import {
  beatDelay,
  duration,
  easeInOut,
  easeOut,
  listStagger,
  listStaggerMax,
} from "@/lib/motion";

export const metadata: Metadata = {
  title: "Design reference",
  description: "Every component of the panel in each of its states, with the motion specification.",
  robots: { index: false },
};

type SearchParams = Promise<Record<string, string | string[] | undefined>>;

function one(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

const NAV: { id: string; label: string }[] = [
  { id: "tokens", label: "Tokens and type" },
  { id: "labels", label: "Status labels" },
  { id: "strokes", label: "Strokes" },
  { id: "traces", label: "Pen line and motion" },
  { id: "pulse", label: "Pulse line and history" },
  { id: "tag", label: "Specimen tag" },
  { id: "register", label: "Accession register" },
  { id: "report", label: "Report parts" },
  { id: "timeline", label: "Run timeline" },
  { id: "ticker", label: "Ticker" },
  { id: "states", label: "Loading, empty and error" },
  { id: "form-states", label: "Add-target form states" },
  { id: "controls", label: "Controls" },
  { id: "motion", label: "Motion specification" },
];

const TOKENS: { name: string; hex: string; swatch: string; use: string }[] = [
  { name: "ground", hex: "#1a1e1f", swatch: "bg-ground", use: "Page ground" },
  { name: "surface", hex: "#232829", swatch: "bg-surface", use: "Catalogue cards, table panels" },
  { name: "raised", hex: "#2c3233", swatch: "bg-raised", use: "Menus, popovers, skeleton blocks" },
  { name: "well", hex: "#121516", swatch: "bg-well", use: "Recessed: inputs, code, the chart paper" },
  { name: "ink", hex: "#e9ebe6", swatch: "bg-ink", use: "Text, 14 to 1 on ground" },
  { name: "ink-soft", hex: "#aab2ad", swatch: "bg-ink-soft", use: "Secondary text, 7.7 to 1 on ground" },
  { name: "rule", hex: "#3a4244", swatch: "bg-rule", use: "Decorative rules and grid" },
  { name: "rule-strong", hex: "#7c8886", swatch: "bg-rule-strong", use: "Control edges, 4.6 to 1 on ground" },
  { name: "verdigris", hex: "#86cdb4", swatch: "bg-verdigris", use: "The beat, tested work, the focus ring, 9.1 to 1" },
  { name: "gold", hex: "#d9b45f", swatch: "bg-gold", use: "The specimen tag only" },
  { name: "gold-ink", hex: "#1d1708", swatch: "bg-gold-ink", use: "Text on the tag, 9.0 to 1 on gold" },
  { name: "gold-ink-soft", hex: "#33290c", swatch: "bg-gold-ink-soft", use: "Field names on the tag, 7.3 to 1 on gold" },
  { name: "rose", hex: "#eeaaa8", swatch: "bg-rose", use: "Removed diff lines and invalid fields, always with a sign or a message" },
];

const TYPE_SCALE: { cls: string; name: string; use: string }[] = [
  { cls: "text-xs", name: "text-xs, 13px", use: "Table notes, captions on dense lists" },
  { cls: "text-sm", name: "text-sm, 14px", use: "Labels, hints, table text, buttons" },
  { cls: "text-base", name: "text-base, 17px", use: "Body text" },
  { cls: "text-lg", name: "text-lg, 20px", use: "Section headings inside a page" },
  { cls: "text-xl", name: "text-xl, 26px", use: "Page sections" },
  { cls: "text-2xl", name: "text-2xl, 26 to 34px", use: "Page title, one per page" },
];

export default async function DesignPage({ searchParams }: { searchParams: SearchParams }) {
  const sp = await searchParams;

  const beatParsed = Number.parseInt(one(sp.beat) ?? "0", 10);
  const beatKey = Number.isFinite(beatParsed) && beatParsed >= 0 ? Math.min(beatParsed, 9999) : 0;
  const formDemo = formDemos.find((d) => d.key === one(sp.form)) ?? formDemos[0];

  const emogi = getPaper("emogi");
  const runningPaper = demoPapers.find((p) => p.running !== null) ?? null;
  const failedPaper = getPaper("sample-5");
  const unchecked = getPaper("sample-3");
  const counters = getBoardCounters();
  const fixedFinding = emogiReport.findings[0];

  return (
    <div className="wrap pt-8 pb-16 lg:pt-10">
      <h1 className="text-2xl">Design reference</h1>
      <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
        Every component of the panel in each of its states. The page is for the people who build
        the panel; it is not linked from the site.
      </p>
      <IllustrativeNote className="mt-2">
        Illustrative: papers and repositories are real, their checks are examples. Samples marked
        synthetic are invented.
      </IllustrativeNote>

      <nav aria-label="On this page" className="mt-6">
        <ul className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
          {NAV.map((n) => (
            <li key={n.id}>
              <a className="link" href={`#${n.id}`}>
                {n.label}
              </a>
            </li>
          ))}
        </ul>
      </nav>

      <div className="mt-10 grid gap-14">
        <Section
          id="tokens"
          title="Tokens and type"
          intro="Graphite ground, one verdigris line, and a gold tag that appears nowhere else. Type is IBM Plex Sans with IBM Plex Mono for identifiers, paths, dates and code."
        >
          <Table>
            <TableCaption>Colour tokens. Swatches use the token classes themselves.</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Token</TableHead>
                <TableHead scope="col">Value</TableHead>
                <TableHead scope="col">Use</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {TOKENS.map((t) => (
                <TableRow key={t.name}>
                  <TableHead scope="row" className="h-auto py-2.5 font-normal break-all text-ink">
                    <span className="flex items-center gap-3">
                      <span
                        aria-hidden="true"
                        className={`size-5 shrink-0 rounded-sm border border-rule-strong ${t.swatch}`}
                      />
                      <code>{t.name}</code>
                    </span>
                  </TableHead>
                  <TableCell className="py-2.5 whitespace-nowrap">
                    <code>{t.hex}</code>
                  </TableCell>
                  <TableCell className="py-2.5 whitespace-normal">{t.use}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>

          <Specimen title="Type scale">
            <ul className="grid gap-3">
              {TYPE_SCALE.map((t) => (
                <li
                  key={t.name}
                  className="grid items-baseline gap-x-6 border-t border-rule pt-3 md:grid-cols-[13rem_minmax(0,1fr)_minmax(0,16rem)]"
                >
                  <span className="text-sm text-ink-soft">{t.name}</span>
                  <span className={`${t.cls} font-medium`}>Notebook on the cabinet shelf</span>
                  <span className="text-sm text-ink-soft">{t.use}</span>
                </li>
              ))}
              <li className="grid items-baseline gap-x-6 border-t border-rule pt-3 md:grid-cols-[13rem_minmax(0,1fr)_minmax(0,16rem)]">
                <span className="text-sm text-ink-soft">Plex Mono</span>
                <code className="text-base">2021.0412-s42256-021-00325-y</code>
                <span className="text-sm text-ink-soft">Accession numbers, DOIs, paths, dates</span>
              </li>
            </ul>
          </Specimen>
        </Section>

        <Section
          id="labels"
          title="Status labels"
          intro="The five public labels, shown as the data writes them. The text carries the status; the glyph is a second cue and colour a third."
        >
          <Specimen title="Sizes: sm, md, lg">
            <ul className="grid gap-5">
              {LABEL_ORDER.map((key) => (
                <li
                  key={key}
                  className="grid items-center gap-x-8 gap-y-2 border-t border-rule pt-4 lg:grid-cols-[repeat(3,auto)_minmax(0,1fr)] lg:justify-start"
                >
                  <StatusBadge label={LABELS[key].text} size="sm" />
                  <StatusBadge label={LABELS[key].text} size="md" />
                  <StatusBadge label={LABELS[key].text} size="lg" />
                  <span className="text-sm text-ink-soft">{LABELS[key].meaning}</span>
                </li>
              ))}
            </ul>
          </Specimen>
          <Specimen
            title="Link states and the neutral note"
            note="Link dead and Could not be checked are link states and stay in separate groups. Last check failed on a date is a neutral note beside a label that did not change."
          >
            {failedPaper ? (
              <div className="grid max-w-[34rem] gap-3">
                <StatusBadge label={failedPaper.label} />
                {failedPaper.lastCheckFailedAt ? (
                  <FailedCheckNote date={failedPaper.lastCheckFailedAt} />
                ) : null}
              </div>
            ) : null}
          </Specimen>
        </Section>

        <Section
          id="strokes"
          title="Strokes"
          intro="The pulse history has its own vocabulary of strokes, drawn apart from the five label glyphs."
        >
          <StrokeVocabulary />
        </Section>

        <Section
          id="traces"
          title="Pen line and motion"
          intro="The same pen line in four modes. Only transform, opacity and stroke offset move."
        >
          <TraceModes beatKey={beatKey} />
        </Section>

        <Section
          id="pulse"
          title="Pulse line and history"
          intro="The board shows the last 12 checks in 96 by 24 px. The paper page shows the whole line on graph paper with a month axis, notes beside each stretch and a table of every check."
        >
          <Specimen title="Pulse line, the board sparkline" note="96 by 24 px, 8 px for each check, newest on the right.">
            <ul className="grid gap-3">
              {sparkSamples.map((s) => (
                <li
                  key={s.id}
                  className="flex flex-wrap items-center gap-x-6 gap-y-1 border-t border-rule pt-3"
                >
                  <PulseLine points={s.points} running={s.running} className="shrink-0" />
                  <span className="text-sm text-ink-soft">{s.name}</span>
                </li>
              ))}
            </ul>
          </Specimen>

          {emogi ? (
            <Specimen title="Pulse history with a tested fix" note="Flat with ticks, a lifted pen, then beats again.">
              <PulseHistory
                checks={emogi.checks}
                running={emogi.running}
                asOf={DEMO_TODAY}
                summary={emogi.historySummary}
                headingId="ph-fixed"
              />
            </Specimen>
          ) : null}

          {runningPaper ? (
            <Specimen
              title="Pulse history while a check runs"
              note="The moving pulse follows the last check. The label and the report stay as they were until the check ends."
            >
              <PulseHistory
                checks={runningPaper.checks}
                running={runningPaper.running}
                asOf={DEMO_TODAY}
                summary={runningPaper.historySummary}
                headingId="ph-running"
              />
            </Specimen>
          ) : null}

          <Specimen title="Pulse history before any check">
            <PulseHistory
              checks={[]}
              running={null}
              asOf={DEMO_TODAY}
              summary="No check has finished for this paper yet."
              headingId="ph-empty"
            />
          </Specimen>

          <Specimen title="Neutral note for a check that did not finish">
            <div className="grid max-w-[34rem] gap-3">
              <FailedCheckNote date="2026-11-30" />
              <FailedCheckNote date="2026-11-30" showStroke={false} />
              <FailedCheckNote date="2026-11-30" explain={false} />
            </div>
          </Specimen>
        </Section>

        <Section
          id="tag"
          title="Specimen tag"
          intro="A die-cut tag with no punched hole. The accession number comes from the publication date and the DOI suffix. Fields are published, venue, repository, notebook and condition."
        >
          <div className="grid items-start gap-8 md:grid-cols-2 lg:grid-cols-[22rem_22rem_minmax(0,1fr)]">
            {emogi ? (
              <AccessionTag
                accession={accessionNumber(emogi.publishedOn, emogi.doi)}
                label={emogi.label}
                fields={tagFieldsFor(emogi)}
                as="h3"
              />
            ) : null}
            {unchecked ? (
              <AccessionTag
                accession={accessionNumber(unchecked.publishedOn, unchecked.doi)}
                label={unchecked.label}
                fields={tagFieldsFor(unchecked)}
                as="h3"
              />
            ) : null}
            <div className="min-w-0 md:col-span-2 lg:col-span-1">
            <Table>
              <TableCaption>Every text on the tag, with its contrast on the gold.</TableCaption>
              <TableHeader>
                <TableRow>
                  <TableHead scope="col">Text</TableHead>
                  <TableHead scope="col">Pair</TableHead>
                  <TableHead scope="col">Ratio</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {tagContrast.map((c) => (
                  <TableRow key={c.id}>
                    <TableHead scope="row" className="h-auto py-3 align-top font-normal whitespace-normal text-ink">
                      <code>{c.text}</code>
                      <span className="mt-1 block text-sm text-ink-soft">{c.used}</span>
                    </TableHead>
                    <TableCell className="py-3 align-top whitespace-nowrap">
                      <code>{c.fg}</code> on <code>{c.bg}</code>
                    </TableCell>
                    <TableCell className="py-3 align-top whitespace-nowrap">{c.ratio}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            </div>
          </div>
        </Section>

        <Section
          id="register"
          title="Accession register"
          intro="A new target is taken in as a specimen. The form shows the tag it will get, with the number pending and every slot empty, and the engine fills them. The rules below say how the number is built and what it is not."
        >
          <RegisterSection paper={emogi} />
        </Section>

        <Section
          id="report"
          title="Report parts"
          intro="The pieces of a report. The first finding is from the illustrative EMOGI report; the other findings and claims are synthetic and carry no result from any paper."
        >
          <Specimen title="Finding with a tested fix and its diff">
            <FindingCard finding={fixedFinding} />
          </Specimen>

          <Specimen
            title="Finding states: fix tried with no effect, fix not tried, scientific cell"
            note="A fix is shown as working only when it ran in the sandbox. A scientific cell is never repaired."
          >
            <div className="grid gap-12">
              {designFindings.map((f) => (
                <FindingCard key={f.id} finding={f} />
              ))}
            </div>
          </Specimen>

          {fixedFinding.fix ? (
            <Specimen title="Diff view on its own" note="Added, removed and unchanged lines keep their plus, minus and space, so the change reads without colour.">
              <div className="max-w-[var(--measure)]">
                <DiffView lines={fixedFinding.fix.diff} target={fixedFinding.fix.target} />
              </div>
            </Specimen>
          ) : null}

          <Specimen
            title="Claim table"
            note="Verdicts are lowercase words with an icon. Qualitative claims say LLM assessment, low confidence."
          >
            <div className="max-w-[46rem]">
              <ClaimTable claims={designClaims} emptyNote="No claims were compared in this check." />
            </div>
          </Specimen>

          <Specimen title="Claim table before claims are compared">
            <ClaimTable
              claims={[]}
              emptyNote="Claims are compared from level 2. This check reached level 1, so there is nothing to compare yet."
            />
          </Specimen>

          <Specimen title="Links in separate groups">
            <LinksSection links={designLinks} />
          </Specimen>

          <Specimen title="Environment, version used, badge and removal request">
            <aside
              aria-label="Record of a check"
              className="max-w-[var(--side)] rounded-md border border-rule bg-surface px-5 [&>*]:border-t [&>*]:border-rule [&>*]:py-5 [&>*:first-child]:border-t-0"
            >
              <EnvironmentList entries={emogiReport.environment} />
              <CurrentVersion info={emogiReport.currentVersion} />
              <BadgePreview label={emogiReport.label} date={emogiReport.badgeDate} />
              <RemovalRequest />
            </aside>
          </Specimen>
        </Section>

        <Section
          id="timeline"
          title="Run timeline"
          intro="The eight states of a run, each with its state in words. The running stage carries a small live pulse."
        >
          <div className="grid items-start gap-8 md:grid-cols-2 lg:grid-cols-3">
            <Specimen title="Running now: done, running, waiting">
              <Timeline stages={stagesRunning} headingId="tl-running" />
            </Specimen>
            <Specimen title="Finished, with a skipped stage">
              <Timeline stages={stagesSkipped} headingId="tl-done" />
            </Specimen>
            <Specimen title="Check that did not finish">
              <Timeline stages={stagesEndedEarly} headingId="tl-ended" />
              <FailedCheckNote date="2026-11-30" className="mt-4" />
            </Specimen>
          </div>
        </Section>

        <Section
          id="ticker"
          title="Ticker"
          intro="Numbers count up once, 900 ms, ease-out. They are computed from the fixtures. Under reduced motion the final number shows at once."
        >
          <dl className="grid max-w-[34rem] grid-cols-3 gap-x-6 border-t border-rule pt-4">
            <LiveCounter value={counters.publicPapers} label="Public papers" />
            <LiveCounter value={counters.rerunsThisWeek} label="Notebooks re-run this week" />
            <LiveCounter value={counters.testedFixes} label="Tested fixes" />
          </dl>
        </Section>

        <Section
          id="states"
          title="Loading, empty and error"
          intro="Skeletons breathe in opacity only and hold still under reduced motion."
        >
          <Specimen title="Board skeleton">
            <div role="status" className="max-w-[46rem]">
              <span className="sr-only">Loading the board</span>
              {[0, 1, 2, 3, 4].map((i) => (
                <div key={i} className="flex items-center gap-4 border-t border-rule py-3">
                  <Skeleton className="h-4 w-2/5" />
                  <Skeleton className="ml-auto h-4 w-24" />
                  <Skeleton className="h-6 w-24" />
                </div>
              ))}
            </div>
          </Specimen>

          <Specimen title="Paper page skeleton">
            <div role="status" className="grid max-w-[46rem] gap-6 md:grid-cols-[minmax(0,1fr)_14rem]">
              <span className="sr-only">Loading the paper</span>
              <div className="grid content-start gap-3">
                <Skeleton className="h-7 w-4/5" />
                <Skeleton className="h-7 w-3/5" />
                <Skeleton className="mt-4 h-4 w-full" />
                <Skeleton className="h-4 w-11/12" />
                <Skeleton className="h-36 w-full" />
              </div>
              <Skeleton className="h-64 w-full" />
            </div>
          </Specimen>

          <Specimen title="Empty state">
            <EmptyState
              title="No papers match these filters"
              as="h3"
              action={<Button variant="outline">Clear the filters</Button>}
              className="max-w-[46rem]"
            >
              <p>Nothing on the board has this label yet. Clear the filters to see every paper.</p>
            </EmptyState>
          </Specimen>

          <Specimen title="Not-found state">
            <ErrorState
              level={2}
              title="We could not find that page"
              className="px-0 py-6 sm:py-6"
            >
              <p>The address may be mistyped, or the page was removed at an author&rsquo;s request.</p>
            </ErrorState>
          </Specimen>

          <Specimen title="Error state with retry">
            <RetryDemo />
          </Specimen>
        </Section>

        <Section
          id="form-states"
          title="Add-target form states"
          intro="The form below is the real one, started in the chosen state. It posts to the stub Server Action, so typing and submitting also work."
        >
          <nav aria-label="Form state">
            <p className="mb-2 text-sm text-ink-soft">
              Showing: <strong className="font-medium text-ink">{formDemo.label}</strong>
            </p>
            <ul className="flex flex-wrap gap-2">
              {formDemos.map((d) => {
                const current = d.key === formDemo.key;
                return (
                  <li key={d.key}>
                    <Button
                      asChild
                      variant="outline"
                      size="sm"
                      className={current ? "border-ink bg-ink/10" : undefined}
                    >
                      <Link
                        href={`/design?form=${d.key}#form-states`}
                        aria-current={current ? "true" : undefined}
                      >
                        {d.label}
                      </Link>
                    </Button>
                  </li>
                );
              })}
            </ul>
          </nav>
          <div>
            <AddTargetTabs
              tagHeading="h3"
              key={formDemo.key}
              action={addTarget}
              initialState={formDemo.state}
              initialType={formDemo.type}
              initialQuery={formDemo.query}
              initialChannel={formDemo.channel}
              initialDestination={formDemo.destination}
              initialLinkFrequency={formDemo.linkFrequency}
              initialCodeFrequency={formDemo.codeFrequency}
            />
          </div>
        </Section>

        <Section
          id="controls"
          title="Controls"
          intro="The shadcn controls, restyled onto the tokens. Every state is shown."
        >
          <ControlStates />
        </Section>

        <Section
          id="motion"
          title="Motion specification"
          intro="The same values live in lib/motion.ts and as CSS variables. Only transform and opacity move; colour may change on hover and press. Nothing uses transition: all."
        >
          <Table>
            <TableCaption>Duration tokens.</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Token</TableHead>
                <TableHead scope="col">Duration</TableHead>
                <TableHead scope="col">Where it applies</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(
                [
                  ["press", duration.press, "Buttons and toggles sink 1px while pressed."],
                  ["hover", duration.hover, "Colour and border change on hover. Focus has no transition: the outline appears at once."],
                  ["list", duration.list, `Rows entering, leaving or moving when a board filter changes. Stagger ${Math.round(listStagger * 1000)} ms a row, at most ${listStaggerMax} rows.`],
                  ["page", duration.page, "A page fades in and rises 6px."],
                  ["ticker", duration.ticker, "A number counting up to its value."],
                  ["beat", duration.beat, `The newest beat draws in once, after ${Math.round(beatDelay * 1000)} ms. It never loops.`],
                  ["live", duration.live, "One pass of the live pulse. It loops only while a check runs."],
                ] as [string, number, string][]
              ).map(([name, seconds, where]) => (
                <TableRow key={name}>
                  <TableHead scope="row" className="h-auto py-2.5 font-normal text-ink">
                    <code>{name}</code>
                  </TableHead>
                  <TableCell className="py-2.5 whitespace-nowrap">
                    <code>{Math.round(seconds * 1000)} ms</code>
                  </TableCell>
                  <TableCell className="py-2.5 whitespace-normal">{where}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>

          <Table>
            <TableCaption>Easing tokens.</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Token</TableHead>
                <TableHead scope="col">Curve</TableHead>
                <TableHead scope="col">Used for</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow>
                <TableHead scope="row" className="h-auto py-2.5 font-normal text-ink">
                  <code>ease-out</code>
                </TableHead>
                <TableCell className="py-2.5 whitespace-nowrap">
                  <code>cubic-bezier({easeOut.join(", ")})</code>
                </TableCell>
                <TableCell className="py-2.5 whitespace-normal">
                  Everything that enters: pages, rows, the beat, the ticker.
                </TableCell>
              </TableRow>
              <TableRow>
                <TableHead scope="row" className="h-auto py-2.5 font-normal text-ink">
                  <code>ease-in-out</code>
                </TableHead>
                <TableCell className="py-2.5 whitespace-nowrap">
                  <code>cubic-bezier({easeInOut.join(", ")})</code>
                </TableCell>
                <TableCell className="py-2.5 whitespace-normal">Movement between two visible places.</TableCell>
              </TableRow>
            </TableBody>
          </Table>

          <Specimen title="Reduced motion">
            <ul className="grid max-w-[var(--measure)] list-disc gap-1 pl-5">
              <li>Tickers show the final number.</li>
              <li>The beat is drawn, with no draw-in.</li>
              <li>The live pulse becomes a static marked segment with the same text.</li>
              <li>Pages and lists appear without movement.</li>
              <li>Skeletons hold still.</li>
            </ul>
          </Specimen>
        </Section>
      </div>
    </div>
  );
}
