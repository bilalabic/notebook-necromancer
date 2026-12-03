import { redirect } from "next/navigation";

/** The landing page comes with web-panel step 19. Until then the board is the front door. */
export default function Home() {
  redirect("/explore");
}
