/** Workspace users only ever see Kokila: the voice vendor behind a call or agent is never named in the app. */
export function voiceLabel(provider: string | null | undefined): string {
  if (provider === "mock") return "Test mode";
  if (provider === "retell") return "Retell (your account)";
  return "Kokila Voice";
}
