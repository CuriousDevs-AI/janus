/**
 * Extra API paths the browser may call for knowledge, on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 */
export const knowledgeRoutes: RegExp[] = [
  /^knowledge\/(sources(\/(text|fact|url|file|\d+(\/(file|reindex|approve))?))?|settings|search|ask|semantic)$/,
  /^knowledge\/chats\/\d+\/suggest$/,
];
