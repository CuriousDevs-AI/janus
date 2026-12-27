/**
 * An id for a new record in a store the company shares ("pv-1b9d6bcd-…"). It is random, because people
 * save at the same moment, and records with one id are merged as one record changed twice
 * (merge-copies.ts). Older records keep ids made of the time or a counter, so an id says nothing
 * about when a record was made or in what order.
 */
export const newId = (prefix: string): string => `${prefix}-${crypto.randomUUID()}`;
