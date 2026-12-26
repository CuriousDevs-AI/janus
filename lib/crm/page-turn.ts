/** Where the pointer was when a page of a list was turned, whether by touch, and when the new
 * page showed. */
export type TurnSpot = { x: number; y: number; touch: boolean; at: number };

// A mouse at rest barely moves; two taps of a finger land further apart.
const REST_PX = { mouse: 10, touch: 30 };
// A finger leaves no trace between taps, so a tap at the same place counts again after this.
const TOUCH_MS = 3000;

/** Whether this point is still the place where the page was turned: a click there was aimed at
 * the pager, not at what the new page put under it. */
export function restsOnTurn(spot: TurnSpot | null, x: number, y: number, now: number): boolean {
  if (!spot) return false;
  if (spot.touch && now - spot.at > TOUCH_MS) return false;
  return Math.hypot(x - spot.x, y - spot.y) <= (spot.touch ? REST_PX.touch : REST_PX.mouse);
}
