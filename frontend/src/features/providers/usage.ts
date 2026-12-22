interface RecordedUsage {
  provider?: { demo?: unknown }
}

/** Whether the built-in demo answered, from the provider an analysis or an agent run recorded with its usage. */
export function answeredByDemo(usage: unknown): boolean {
  return (usage as RecordedUsage | null | undefined)?.provider?.demo === true
}
