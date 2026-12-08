import { notFound } from "next/navigation";

/** Any address inside the app that matches no page: the app's own not-found page, with its menus. */
export default function MissingPage() {
  notFound();
}
