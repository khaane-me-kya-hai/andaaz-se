import type { Metadata } from "next";
import { SessionShell } from "../components/session";
import "./globals.css";

export const metadata: Metadata = {
  title: "Andaaz Se | Family cookbook",
  description: "Preserve your family’s cooking in the cook’s own words.",
  referrer: "no-referrer",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body><SessionShell>{children}</SessionShell></body></html>;
}
