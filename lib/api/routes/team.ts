/**
 * Extra API paths the browser may call for Team Chat (/team), on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 */
export const teamRoutes: RegExp[] = [
  // Who is online, the keep-alive ping, my status, typing, and my own notes chat.
  /^team\/(presence|heartbeat|status|notes|typing(\/\d+)?)$/,
  // Saved messages, threads I follow, scheduled messages, and link previews.
  /^team\/(saved|threads|scheduled(\/\d+)?|link-preview)$/,
  // One chat: details, pinned and media, members, favourite, mute, topic, settings, schedule a message.
  /^team\/spaces\/\d+\/(detail|pinned|media|members(\/\d+)?|favourite|mute|topic|settings|schedule)$/,
  /^team\/channels\/\d+\/members(\/\d+)?$/,
  // One message: pin, save, seen by, details, forward.
  /^team\/messages\/\d+\/(pin|unpin|save|unsave|seen|info|forward)$/,
  /^team\/voice\/\d+\/history$/,
];
