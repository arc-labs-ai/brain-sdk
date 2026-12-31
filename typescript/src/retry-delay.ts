/** Apply positive jitter within the remaining wait budget. */
export function overloadDelayMs(floor: number, remaining: number): number | null {
  if (!(floor >= 0 && floor <= remaining)) return null;
  return floor + Math.random() * (Math.min(floor * 1.2, remaining) - floor);
}
