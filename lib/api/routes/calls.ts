/**
 * Calls (backend/janus_api/callintel/router.py): transcription settings, each recorded call's
 * transcript, summary and insights, and the team's call insights; plus the recording's audio by a
 * signed link that works for 15 minutes (call-intel/audio/<link>, no sign-in needed).
 */
export const callIntelRoutes: RegExp[] = [
  /^call-intel\/(settings|insights|backfill|calls(\/\d{1,18}(\/(audio-link|retry|ask))?)?)$/,
];

/** The recording itself: played by the browser's audio player, which cannot send headers. */
export const callAudioRoute = (route: string) => /^call-intel\/audio\/\d{1,18}-\d{1,18}-\d{1,12}-[0-9a-f]{40}$/.test(route);
