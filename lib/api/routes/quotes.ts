/**
 * Extra API paths the browser may call for quotes, on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 *
 * PDFs do not go through this JSON bridge: the signed-in download is app/print/quotes/[id]/pdf,
 * and the customer's link (/q/[token]) talks to the API from its own route handlers.
 */
export const quotesRoutes: RegExp[] = [
  /^quotes\/(summary|settings)$/,
  /^quotes\/\d+\/(refresh|duplicate|cancel|request-approval|approve|reject-approval|reminders|send|send-options|events)$/,
  /^quotes\/\d+\/items\/\d+\/hsn$/,
  /^gst\/rates$/,
  // Price books, role discount limits and e-signatures (signed copies are files: app/print/quotes/[id]/signed).
  /^price-books(\/(\d+|assign))?$/,
  /^quotes\/discount-limits$/,
  /^quotes\/\d+\/(price|signature|countersign)$/,
  /^(deals|contacts)\/\d+\/price-book$/,
  // Deal pricing lines priced from the books: a new line's price, and taking the book prices again.
  /^deals\/\d+\/(line-price|items\/book-prices)$/,
];
