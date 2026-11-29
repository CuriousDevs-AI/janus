import { redirect } from "next/navigation";

/** The company's activity is its audit log, in Business Management; this older page went there. */
export default function ActivityRedirect() {
  redirect("/audit?workspace=business");
}
