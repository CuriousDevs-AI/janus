/**
 * Portfolio: every company a person owns, or was shared, side by side.
 *
 * Other code uses only what is exported here. Inside: `components/` holds one file per view,
 * `lib/` the plain functions they share, and `types.ts` what the /portfolio API returns.
 */
export { PortfolioPage } from "@/features/portfolio/portfolio-page";
export { ChoosePlan } from "@/features/portfolio/components/choose-plan";
export { Plan } from "@/features/portfolio/components/plan";
export type { PortfolioAsked, PortfolioCompany, PortfolioPeriod, PortfolioPeriodKey, PortfolioRetention, PortfolioSummary, PortfolioTrends } from "@/features/portfolio/types";
// Business Management shows one company with the Portfolio's figures and words for them.
export { change, day, dealMoney, healthName, healthTone, HIDDEN_FOR_ROLE, inr, todayIst } from "@/features/portfolio/lib/format";
export { usePortfolioApi, invalidatePortfolioCache } from "@/features/portfolio/lib/use-portfolio-api";
// Janus Intelligence in Business Management is the Portfolio's, for the one company.
export { Intelligence, type DepartmentChat } from "@/features/portfolio/components/intelligence";
export { KnowledgeCard } from "@/features/portfolio/components/intelligence-setup";
export { WorkInbox } from "@/features/portfolio/components/work-inbox";
// Business Settings shows and edits the same company record the Portfolio does.
export { BusinessModelSelect, CompanyEditor, PeopleList, entityNames, roleNames } from "@/features/portfolio/components/company-editor";
export { businessModels } from "@/features/portfolio/lib/business";
export type { EntityType, LeaderRole, PortfolioPersonRecord, PortfolioRegistration } from "@/features/portfolio/types";
export { RATE_MINIMUM } from "@/features/portfolio/lib/rates";
// The Business Overview counts the period's salaries as the Portfolio does, so profit after salaries is one figure.
export { payrollFor } from "@/features/portfolio/lib/salaries";
export { Advisor } from "@/features/portfolio/components/advisor";
export { KeyRatios } from "@/features/portfolio/components/key-ratios";
export { fetchPortfolioLogo, readPortfolioLogo, savePortfolioLogo } from "@/features/portfolio/lib/logos";
// Settings → AI offers the same providers and models when the company adds its own key.
export { freeChoices, paidProviders, providerName, type AiChoice } from "@/features/portfolio/lib/ai";
export type { AiProvider, PortfolioModels } from "@/features/portfolio/types";
// Settings → AI and CRM's Janus Intelligence set up the company's key with the same dialog.
export { SetupModelDialog, type KeyTarget } from "@/features/portfolio/components/ai-setup";
