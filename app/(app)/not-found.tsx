import Link from "next/link";
import { SearchX } from "lucide-react";
import { EmptyState } from "@/components/shared/empty-state";
import { Button } from "@/components/ui/button";

/** An address inside the app that has no page: said plainly, inside the app's menus, with the way home. */
export default function NotFound() {
  return <div className="mx-auto max-w-[800px] px-6 py-10">
    <EmptyState
      icon={SearchX}
      title="There is no page at this address"
      description="The link may be old or mistyped. Use the menu or Go to to find the page, or go back to your start page."
      action={<Button asChild size="sm"><Link href="/">Go to your start page</Link></Button>}
    />
  </div>;
}
