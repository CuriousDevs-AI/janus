/**
 * CRM Management → Lead scoring (backend/janus_api/crm/scoring_router.py): the company's and each
 * CRM's scoring model, its versions, the live preview and retraining the learned model.
 */
export const scoringRoutes: RegExp[] = [
  /^crm\/lead-scoring(\/(company|\d{1,18})(\/(versions|preview|retrain))?)?$/,
];
