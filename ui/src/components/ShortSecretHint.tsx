/** Rift leaves values this short alone, because hiding a common word everywhere would ruin the text. */
const SHORTEST_HIDDEN = 6;

/** Shown while a login is typed that is too short to be hidden. */
export function ShortSecretHint({ secret }: { secret: string }) {
  if (secret.length === 0 || secret.length >= SHORTEST_HIDDEN) return null;
  return (
    <p className="hint">
      Shorter than {SHORTEST_HIDDEN} characters, so Rift won’t hide it in saved output or from AI
      models.
    </p>
  );
}
