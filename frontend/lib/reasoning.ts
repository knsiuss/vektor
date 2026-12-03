/**
 * Model families whose OpenAI-compatible endpoint accepts `reasoning_effort`.
 *
 * The provider catalogue does not publish this flag, so the mapping is conservative: a
 * model that is not listed here gets no effort control and no effort field is sent.
 */
const EFFORT_PATTERNS: RegExp[] = [
  /(^|[/\-_.])o[1-4]([/\-_.]|$)/,
  /gpt-5/,
  /deepseek.*(v4|r1|reason)/,
  /qwq/,
  /qwen.*(think|reason)/,
  /glm.*(think|reason)/,
  /grok.*(think|reason)/,
];

export function supportsReasoningEffort(model?: string | null): boolean {
  if (!model) return false;
  const id = model.toLowerCase();
  return EFFORT_PATTERNS.some((pattern) => pattern.test(id));
}