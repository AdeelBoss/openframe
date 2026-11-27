import { z } from "zod";

/**
 * Variants are lists of structured DOM operations. Agents never write HTML or JavaScript
 * for a customer's site: they fill in data, and the snippet's own code builds the change.
 *
 * V1 operations: setText, setAttr, setStyle, hide, createElement.
 * Not in V1: insertHTML (HTML sanitizing is a losing game) and move (layout risk).
 *
 * The snippet (packages/snippet/of.js) re-checks the same rules before applying anything.
 * Keep the two in sync: packages/core/test/snippet-sync.test.ts compares them.
 */

export const ALLOWED_ATTRS = ["href", "title", "aria-label", "alt", "class"] as const;

export const ALLOWED_STYLE_PROPS = [
  "color",
  "background-color",
  "font-size",
  "font-weight",
  "font-style",
  "line-height",
  "letter-spacing",
  "text-align",
  "text-decoration",
  "text-transform",
  "padding",
  "padding-top",
  "padding-right",
  "padding-bottom",
  "padding-left",
  "margin",
  "margin-top",
  "margin-right",
  "margin-bottom",
  "margin-left",
  "border",
  "border-color",
  "border-width",
  "border-style",
  "border-radius",
  "box-shadow",
  "max-width",
] as const;

export const ALLOWED_TAGS = ["span", "p", "strong", "em", "small", "b", "i", "a", "button", "div", "li", "h2", "h3", "h4"] as const;

/** Relative URLs (/path, #anchor, ?query) or absolute https URLs. Nothing else. */
export const SAFE_HREF = /^(\/(?!\/)|#|\?|https:\/\/)[^\s\u0000-\u001f]*$/;
export const SAFE_CLASS = /^[a-zA-Z0-9_ -]{0,200}$/;
/** Plain CSS values only: no url(), functions other than rgb/rgba/hsl/hsla, no !important. */
export const SAFE_CSS_VALUE = /^(?!.*!)(?:[#a-zA-Z0-9.,%\s-]|(?:rgba?|hsla?)\([0-9.,%\s]+\))+$/;

const Selector = z.string().min(1).max(300);
const Position = z.enum(["beforebegin", "afterbegin", "beforeend", "afterend"]);

const AttrName = z.enum(ALLOWED_ATTRS);

function attrValueOk(name: string, value: string): boolean {
  if (name === "href") return SAFE_HREF.test(value);
  if (name === "class") return SAFE_CLASS.test(value);
  return value.length <= 300 && !/[\u0000-\u001f]/.test(value);
}

const Attrs = z
  .partialRecord(AttrName, z.string().max(2000))
  .superRefine((attrs, ctx) => {
    for (const [name, value] of Object.entries(attrs)) {
      if (!attrValueOk(name, value)) ctx.addIssue({ code: "custom", path: [name], message: `unsafe value for ${name}` });
    }
  });

const Styles = z
  .partialRecord(z.enum(ALLOWED_STYLE_PROPS), z.string().max(100).regex(SAFE_CSS_VALUE, "unsafe CSS value"))
  .refine((s) => Object.keys(s).length > 0, "styles is empty");

export const DomOp = z.discriminatedUnion("op", [
  z.strictObject({ op: z.literal("setText"), selector: Selector, text: z.string().max(2000) }),
  z
    .strictObject({ op: z.literal("setAttr"), selector: Selector, name: AttrName, value: z.string().max(2000) })
    .refine((o) => attrValueOk(o.name, o.value), { message: "unsafe attribute value", path: ["value"] }),
  z.strictObject({ op: z.literal("setStyle"), selector: Selector, styles: Styles }),
  z.strictObject({ op: z.literal("hide"), selector: Selector }),
  z.strictObject({
    op: z.literal("createElement"),
    /** The existing element the new one is placed relative to. */
    selector: Selector,
    position: Position,
    tag: z.enum(ALLOWED_TAGS),
    text: z.string().max(500),
    attrs: Attrs.default({}),
    styles: Styles.optional(),
  }),
]);
export type DomOp = z.infer<typeof DomOp>;

const Id = z.string().regex(/^[a-zA-Z0-9_-]{1,64}$/, "IDs use letters, digits, - and _ (max 64)");
const PagePath = z.string().startsWith("/").max(500);

export const Goal = z.discriminatedUnion("type", [
  z.strictObject({ id: Id, type: z.literal("click"), selector: Selector }),
  z.strictObject({ id: Id, type: z.literal("submit"), selector: Selector }),
  z.strictObject({ id: Id, type: z.literal("pageview"), path: PagePath }),
]);
export type Goal = z.infer<typeof Goal>;

export const Variant = z.strictObject({
  id: Id,
  weight: z.number().positive().max(100),
  ops: z.array(DomOp).max(30),
});
export type Variant = z.infer<typeof Variant>;

export const EXPERIMENT_STATUSES = ["draft", "live", "paused", "concluded"] as const;
export type ExperimentStatus = (typeof EXPERIMENT_STATUSES)[number];

/**
 * real: runs on a real website with real visitors through the snippet.
 * simulation: generated visitors and outcomes for demos. Never served to the snippet,
 * never accepts snippet events, never mixed into real statistics. Set at creation; immutable.
 */
export const EXPERIMENT_MODES = ["real", "simulation"] as const;
export type ExperimentMode = (typeof EXPERIMENT_MODES)[number];

export const Experiment = z
  .strictObject({
    id: Id,
    name: z.string().min(1).max(200),
    mode: z.enum(EXPERIMENT_MODES),
    status: z.enum(EXPERIMENT_STATUSES),
    /** Exact paths, or prefixes ending in "*". The variant is applied only here. */
    pages: z.array(PagePath).min(1).max(20),
    variants: z.array(Variant).min(2).max(5),
    goals: z.array(Goal).min(1).max(10),
    primary_goal: Id,
    /** The finding this experiment tests, so results flow back into the evidence chain. */
    finding_id: z.string().min(1).optional(),
  })
  .superRefine((exp, ctx) => {
    const [control] = exp.variants;
    if (control && (control.id !== "control" || control.ops.length > 0)) {
      ctx.addIssue({ code: "custom", path: ["variants", 0], message: 'first variant must be "control" with no ops' });
    }
    const variantIds = exp.variants.map((v) => v.id);
    if (new Set(variantIds).size !== variantIds.length) {
      ctx.addIssue({ code: "custom", path: ["variants"], message: "variant IDs must be unique" });
    }
    const goalIds = exp.goals.map((g) => g.id);
    if (new Set(goalIds).size !== goalIds.length) {
      ctx.addIssue({ code: "custom", path: ["goals"], message: "goal IDs must be unique" });
    }
    if (!goalIds.includes(exp.primary_goal)) {
      ctx.addIssue({ code: "custom", path: ["primary_goal"], message: "primary_goal must name one of the goals" });
    }
  });
export type Experiment = z.infer<typeof Experiment>;

/** The subset of these rules the browser snippet enforces again at runtime. */
export function snippetRules(): {
  attrs: readonly string[];
  styleProps: readonly string[];
  tags: readonly string[];
  safeHref: string;
  safeClass: string;
  safeCss: string;
} {
  return {
    attrs: ALLOWED_ATTRS,
    styleProps: ALLOWED_STYLE_PROPS,
    tags: ALLOWED_TAGS,
    safeHref: SAFE_HREF.source,
    safeClass: SAFE_CLASS.source,
    safeCss: SAFE_CSS_VALUE.source,
  };
}
