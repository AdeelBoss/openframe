import { z } from "zod";

/** Every message type that may travel on the bus. Agents subscribe by type. */
export const MESSAGE_TYPES = [
  "task.assigned",
  "site.crawled",
  "finding.proposed",
  "finding.verified",
  "finding.rejected",
  "hypothesis.proposed",
  "variant.built",
  "qa.passed",
  "qa.failed",
  "approval.requested",
  "approval.granted",
  "experiment.live",
  "results.update",
  "experiment.concluded",
  "learning.saved",
  "question.asked",
  "question.answered",
  "decision.recorded",
  "round.completed",
] as const;
export type MessageType = (typeof MESSAGE_TYPES)[number];

export const AGENT_IDS = [
  "orchestrator",
  "scout",
  "auditor",
  "strategist",
  "builder",
  "qa_guard",
  "launcher",
  "analyst",
  "librarian",
  "user",
] as const;
export type AgentId = (typeof AGENT_IDS)[number];

/**
 * Agents may only start a conversation with one of these question kinds.
 * There is no free-form chat between agents.
 */
export const QUESTION_KINDS = [
  "request_evidence",
  "challenge_finding",
  "request_revision",
  "clarify_constraint",
] as const;
export type QuestionKind = (typeof QUESTION_KINDS)[number];

/** Collaboration limits the Orchestrator enforces. */
export const COLLABORATION_LIMITS = {
  maxRoundsPerThread: 2,
  maxOpenThreadsPerRound: 5,
  maxTokensPerThread: 20_000,
} as const;

export const QuestionPayload = z.strictObject({
  kind: z.enum(QUESTION_KINDS),
  question: z.string().min(5).max(1000),
  /** IDs of the findings, variants or messages the question is about. */
  refs: z.array(z.string().min(1)).max(10).default([]),
});
export type QuestionPayload = z.infer<typeof QuestionPayload>;

export const Message = z.strictObject({
  id: z.string().min(1),
  type: z.enum(MESSAGE_TYPES),
  from: z.enum(AGENT_IDS),
  /** null means broadcast to every subscriber of this type. */
  to: z.enum(AGENT_IDS).nullable(),
  project_id: z.string().min(1),
  /** Ties a whole thread together, e.g. the hypothesis or finding ID. */
  correlation_id: z.string().min(1),
  payload: z.record(z.string(), z.unknown()),
  created_at: z.iso.datetime(),
});
export type Message = z.infer<typeof Message>;

export function createMessage(
  fields: Omit<Message, "id" | "created_at"> & Partial<Pick<Message, "id" | "created_at">>,
): Message {
  return Message.parse({
    id: fields.id ?? `msg_${crypto.randomUUID()}`,
    created_at: fields.created_at ?? new Date().toISOString(),
    ...fields,
  });
}
