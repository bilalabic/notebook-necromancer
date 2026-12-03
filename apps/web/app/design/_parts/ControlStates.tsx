import { CircleAlertIcon, InfoIcon, PlusIcon } from "lucide-react";
import { FREQUENCIES } from "@/components/targets/detect-format";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { Toggle } from "@/components/ui/toggle";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { Specimen } from "@/app/design/_parts/Section";

/**
 * The restyled shadcn controls in every state. Hover, pressed and focus are drawn with fixed
 * classes that copy what the real control does, so they show without a pointer. The real
 * controls on this page respond to the pointer and the keyboard as they do everywhere else.
 */

type ButtonVariant = NonNullable<React.ComponentProps<typeof Button>["variant"]>;

const FOCUS = "outline-2 outline-offset-3 outline-verdigris";

const buttonHover: Record<ButtonVariant, string> = {
  default: "bg-verdigris",
  outline: "border-ink bg-ink/10",
  secondary: "border-rule-strong bg-raised",
  ghost: "bg-ink/10",
  destructive: "bg-rose/10",
  link: "decoration-ink",
};

const buttonVariants: ButtonVariant[] = [
  "default",
  "outline",
  "secondary",
  "ghost",
  "destructive",
  "link",
];

function Row({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <h3 className="text-base">{title}</h3>
      <div className="mt-3 grid grid-cols-[repeat(auto-fill,minmax(11rem,1fr))] gap-x-6 gap-y-6">
        {children}
      </div>
    </div>
  );
}

function Cell({ caption, children }: { caption: string; children: React.ReactNode }) {
  return (
    <figure className="m-0 grid content-start justify-items-stretch gap-2">
      <div className="flex min-h-11 items-center">{children}</div>
      <figcaption className="text-sm text-ink-soft">{caption}</figcaption>
    </figure>
  );
}

function FrequencySelect({
  label,
  className,
  disabled,
  invalid,
}: {
  label: string;
  className?: string;
  disabled?: boolean;
  invalid?: boolean;
}) {
  return (
    <Select defaultValue="weekly" disabled={disabled}>
      <SelectTrigger
        aria-label={label}
        aria-invalid={invalid ? true : undefined}
        className={`w-full ${className ?? ""}`}
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {FREQUENCIES.map((f) => (
          <SelectItem key={f.value} value={f.value}>
            {f.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function RadioSample({
  id,
  checked,
  className,
  disabled,
  invalid,
}: {
  id: string;
  checked: boolean;
  className?: string;
  disabled?: boolean;
  invalid?: boolean;
}) {
  return (
    <RadioGroup defaultValue={checked ? "a" : ""} aria-label={`Radio ${id}`} disabled={disabled}>
      <div className="flex items-center gap-3">
        <RadioGroupItem
          id={`design-radio-${id}`}
          value="a"
          className={className}
          aria-invalid={invalid ? true : undefined}
        />
        <Label htmlFor={`design-radio-${id}`}>Slack</Label>
      </div>
    </RadioGroup>
  );
}

export function ControlStates() {
  return (
    <div className="grid gap-10">
      <Specimen
        title="Buttons"
        note="One filled style, outlined secondary actions, quiet ghost. Hover changes colour, pressed sinks 1px, focus is an instant verdigris outline, disabled gets a dashed edge so it differs without colour."
      >
        <div className="grid gap-8">
          {buttonVariants.map((variant) => (
            <Row key={variant} title={variant === "default" ? "Default" : variant[0].toUpperCase() + variant.slice(1)}>
              <Cell caption="Rest">
                <Button variant={variant}>Add target</Button>
              </Cell>
              <Cell caption="Hover, simulated">
                <Button variant={variant} className={buttonHover[variant]}>
                  Add target
                </Button>
              </Cell>
              <Cell caption="Pressed, simulated">
                <Button variant={variant} className={`${buttonHover[variant]} translate-y-px`}>
                  Add target
                </Button>
              </Cell>
              <Cell caption="Focus, simulated">
                <Button variant={variant} className={FOCUS}>
                  Add target
                </Button>
              </Cell>
              <Cell caption="Disabled">
                <Button variant={variant} disabled>
                  Add target
                </Button>
              </Cell>
            </Row>
          ))}
          <Row title="Sizes">
            <Cell caption="xs, 32px">
              <Button variant="outline" size="xs">
                Copy diff
              </Button>
            </Cell>
            <Cell caption="sm, 36px">
              <Button variant="outline" size="sm">
                Copy diff
              </Button>
            </Cell>
            <Cell caption="default, 40px">
              <Button variant="outline">Copy diff</Button>
            </Cell>
            <Cell caption="lg, 44px">
              <Button variant="outline" size="lg">
                Copy diff
              </Button>
            </Cell>
            <Cell caption="icon, 40px">
              <Button variant="outline" size="icon" aria-label="Add a check">
                <PlusIcon aria-hidden="true" />
              </Button>
            </Cell>
          </Row>
        </div>
      </Specimen>

      <Specimen
        title="Text input"
        note="A recessed field with an edge at 4.0 to 1 on the ground and 4.3 to 1 on the well. Invalid shows a rose edge and a message with an icon; the message is the signal."
      >
        <Row title="States">
          <Cell caption="Rest">
            <Input aria-label="Input at rest" placeholder="Paste an identifier" />
          </Cell>
          <Cell caption="Hover, simulated">
            <Input aria-label="Input on hover" placeholder="Paste an identifier" className="border-ink" />
          </Cell>
          <Cell caption="Focus, simulated">
            <Input
              aria-label="Input with focus"
              placeholder="Paste an identifier"
              className={`border-ink ${FOCUS}`}
            />
          </Cell>
          <Cell caption="Filled">
            <Input aria-label="Input with a value" defaultValue="10.5555/synthetic-1" />
          </Cell>
          <Cell caption="Invalid">
            <div className="grid w-full gap-2">
              <Input
                aria-label="Input with a problem"
                defaultValue="not an identifier"
                aria-invalid="true"
                aria-describedby="design-input-problem"
              />
              <p id="design-input-problem" className="flex items-start gap-2 text-sm text-rose">
                <CircleAlertIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                <span>Enter a DOI, an arXiv ID or a notebook link.</span>
              </p>
            </div>
          </Cell>
          <Cell caption="Disabled">
            <Input aria-label="Input, disabled" placeholder="Paste an identifier" disabled />
          </Cell>
        </Row>
      </Specimen>

      <Specimen title="Select" note="The open menu is raised, with a rule edge and a shadow, like tooltips and dialogs.">
        <Row title="States">
          <Cell caption="Rest">
            <FrequencySelect label="Select at rest" />
          </Cell>
          <Cell caption="Hover, simulated">
            <FrequencySelect label="Select on hover" className="border-ink" />
          </Cell>
          <Cell caption="Focus, simulated">
            <FrequencySelect label="Select with focus" className={`border-ink ${FOCUS}`} />
          </Cell>
          <Cell caption="Invalid">
            <FrequencySelect label="Select with a problem" invalid />
          </Cell>
          <Cell caption="Disabled">
            <FrequencySelect label="Select, disabled" disabled />
          </Cell>
        </Row>
      </Specimen>

      <Specimen
        title="Radio"
        note="The checked radio has a filled centre and a verdigris edge, so it reads without colour. The hit area reaches past the circle."
      >
        <Row title="States">
          <Cell caption="Unchecked">
            <RadioSample id="rest" checked={false} />
          </Cell>
          <Cell caption="Checked">
            <RadioSample id="checked" checked />
          </Cell>
          <Cell caption="Hover, simulated">
            <RadioSample id="hover" checked={false} className="border-ink" />
          </Cell>
          <Cell caption="Focus, simulated">
            <RadioSample id="focus" checked={false} className={FOCUS} />
          </Cell>
          <Cell caption="Invalid">
            <RadioSample id="invalid" checked={false} invalid />
          </Cell>
          <Cell caption="Disabled">
            <RadioSample id="disabled" checked={false} disabled />
          </Cell>
          <Cell caption="Disabled, checked">
            <RadioSample id="disabled-checked" checked disabled />
          </Cell>
        </Row>
      </Specimen>

      <Specimen
        title="Toggle and toggle group"
        note="On has an ink edge and a tint, so it shows without colour."
      >
        <Row title="Toggle">
          <Cell caption="Off">
            <Toggle variant="outline" aria-label="Show every check, off">
              Every check
            </Toggle>
          </Cell>
          <Cell caption="On">
            <Toggle variant="outline" defaultPressed aria-label="Show every check, on">
              Every check
            </Toggle>
          </Cell>
          <Cell caption="Hover, simulated">
            <Toggle variant="outline" className="border-ink bg-ink/10" aria-label="Show every check, hover">
              Every check
            </Toggle>
          </Cell>
          <Cell caption="Focus, simulated">
            <Toggle variant="outline" className={`border-ink ${FOCUS}`} aria-label="Show every check, focus">
              Every check
            </Toggle>
          </Cell>
          <Cell caption="Disabled">
            <Toggle variant="outline" disabled aria-label="Show every check, disabled">
              Every check
            </Toggle>
          </Cell>
        </Row>
        <div className="mt-6">
          <ToggleGroup type="single" defaultValue="weekly" variant="outline" aria-label="Frequency, toggle group">
            {FREQUENCIES.map((f) => (
              <ToggleGroupItem key={f.value} value={f.value}>
                {f.label}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        </div>
      </Specimen>

      <Specimen title="Tabs" note="The active tab has full ink and a verdigris underline; the others are quieter and darken their text on hover.">
        <Tabs defaultValue="paper" className="max-w-[28rem]">
          <TabsList aria-label="Tabs sample">
            <TabsTrigger value="paper">Paper</TabsTrigger>
            <TabsTrigger value="person">Person</TabsTrigger>
            <TabsTrigger value="institution">Institution</TabsTrigger>
            <TabsTrigger value="sub_unit" disabled>
              Sub-unit
            </TabsTrigger>
          </TabsList>
          <TabsContent value="paper">Paper tab content.</TabsContent>
          <TabsContent value="person">Person tab content.</TabsContent>
          <TabsContent value="institution">Institution tab content.</TabsContent>
        </Tabs>
      </Specimen>

      <Specimen title="Textarea">
        <Row title="States">
          <Cell caption="Rest">
            <Textarea aria-label="Textarea at rest" placeholder="Write a note" />
          </Cell>
          <Cell caption="Invalid">
            <Textarea aria-label="Textarea with a problem" defaultValue="Too short" aria-invalid="true" />
          </Cell>
          <Cell caption="Disabled">
            <Textarea aria-label="Textarea, disabled" placeholder="Write a note" disabled />
          </Cell>
        </Row>
      </Specimen>

      <Specimen title="Badge" note="Outlined, sentence case. The text says the status; colour only backs it up.">
        <div className="flex flex-wrap items-center gap-3">
          <Badge>Default</Badge>
          <Badge variant="secondary">Plumbing</Badge>
          <Badge variant="outline">Outline</Badge>
          <Badge variant="destructive">Needs attention</Badge>
          <Badge variant="ghost">Ghost</Badge>
        </div>
      </Specimen>

      <Specimen title="Alert and tooltip">
        <div className="grid max-w-[40rem] gap-3">
          <Alert role="status">
            <InfoIcon aria-hidden="true" />
            <AlertTitle>Already monitored</AlertTitle>
            <AlertDescription>This target is already monitored. Nothing was added.</AlertDescription>
          </Alert>
          <Alert variant="destructive" role="status">
            <CircleAlertIcon aria-hidden="true" />
            <AlertTitle>Check the form</AlertTitle>
            <AlertDescription>Choose how often the links are checked.</AlertDescription>
          </Alert>
        </div>
        <div className="mt-5">
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="outline">Hover or focus for a tooltip</Button>
              </TooltipTrigger>
              <TooltipContent>Tooltips carry a shadow, like menus and dialogs.</TooltipContent>
            </Tooltip>
          </TooltipProvider>
        </div>
      </Specimen>
    </div>
  );
}
